"""Création et paiement d'une commande, visibilité des événements non publiés."""
import asyncio
from decimal import Decimal

import dispatcher_pb2
import grpc
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from routes import events, orders, users
from routes.auth import AuthenticatedUser

USER = AuthenticatedUser(id=7, role="user")


class Context:
    def __init__(self, value):
        self.value = value

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, *_args):
        return False


class FakeConnection:
    def __init__(self, order=None, ticket=None):
        self.order = order
        self.ticket = ticket
        self.writes = []

    def acquire(self):
        return Context(self)

    def transaction(self):
        return Context(self)

    async def fetchrow(self, query, *args):
        if "api_request_id = $1" in query:
            return None
        if "FROM users" in query:
            return {"id": args[0]}
        if "UPDATE commandes" in query:
            self.writes.append(query)
            self.order = {**self.order, "status": "paid"}
        if "INSERT INTO commandes" in query:
            self.writes.append(query)
            return {"id": 1, "user_id": args[0], "total": args[1], "status": "pending"}
        return self.order

    async def fetch(self, _query, *_args):
        return [self.ticket]

    async def execute(self, query, *_args):
        self.writes.append(query)


class FakeCache:
    def __init__(self, value=None):
        self.value = value

    async def get(self, _key):
        return self.value

    async def set(self, *_args):
        return None

    async def invalidate_prefix(self, _prefix):
        return None


class FakeDispatcher:
    def __init__(self, available=True):
        self.available = available
        self.submitted = []

    async def SubmitJob(self, request, timeout):
        self.submitted.append(request.order_id)
        if not self.available:
            raise grpc.aio.AioRpcError(
                grpc.StatusCode.UNAVAILABLE, grpc.aio.Metadata(), grpc.aio.Metadata()
            )
        return dispatcher_pb2.SubmitJobResponse(job_id="job-1")


def ticket(status="published", sold=0):
    return {
        "id": 5,
        "price": Decimal("12.50"),
        "quantity_total": 10,
        "quantity_sold": sold,
        "event_status": status,
    }


def buy(connection, quantity=1):
    return asyncio.run(
        orders.create_order(
            body=orders.OrderCreate(items=[{"ticket_id": 5, "quantity": quantity}]),
            current_user=USER,
            db=connection,
            cache=FakeCache(),
        )
    )


def pay(connection, dispatcher):
    return asyncio.run(
        orders.pay_order(id=1, current_user=USER, db=connection, dispatcher=dispatcher)
    )


def order(status="pending", user_id=7):
    return {"id": 1, "user_id": user_id, "total": Decimal("25"), "status": status}


def test_order_total_is_computed_from_database_prices():
    assert buy(FakeConnection(ticket=ticket()), quantity=2)["total"] == Decimal("25")


@pytest.mark.parametrize(
    "unavailable", [ticket(sold=9), ticket(status="draft"), ticket(status="cancelled")]
)
def test_order_is_refused_without_stock_or_when_not_on_sale(unavailable):
    connection = FakeConnection(ticket=unavailable)

    with pytest.raises(HTTPException) as exc:
        buy(connection, quantity=2)

    assert exc.value.status_code == 409
    assert connection.writes == []


def test_payment_marks_the_order_paid_and_submits_a_job():
    dispatcher = FakeDispatcher()

    result = pay(FakeConnection(order=order()), dispatcher)

    assert (result["status"], result["job_id"]) == ("paid", "job-1")
    assert dispatcher.submitted == [1]


def test_payment_survives_an_unavailable_dispatcher():
    result = pay(FakeConnection(order=order()), FakeDispatcher(available=False))

    assert (result["status"], result["job_id"]) == ("paid", None)


def test_paying_twice_does_not_write_twice():
    connection = FakeConnection(order=order(status="paid"))

    assert pay(connection, FakeDispatcher())["status"] == "paid"
    assert connection.writes == []


@pytest.mark.parametrize(
    ("existing", "status_code"),
    [(None, 404), (order(user_id=99), 404), (order(status="cancelled"), 409),
     (order(status="expired"), 409)],
)
def test_payment_refuses_foreign_missing_or_closed_orders(existing, status_code):
    dispatcher = FakeDispatcher()

    with pytest.raises(HTTPException) as exc:
        pay(FakeConnection(order=existing), dispatcher)

    assert exc.value.status_code == status_code
    assert dispatcher.submitted == []


def test_draft_event_is_hidden_from_visitors_even_when_cached():
    draft = {"id": 3, "status": "draft"}

    async def read(is_admin):
        return await events.get_event(
            id=3, db=None, cache=FakeCache(draft), is_admin=is_admin
        )

    with pytest.raises(HTTPException) as exc:
        asyncio.run(read(False))

    assert exc.value.status_code == 404
    assert asyncio.run(read(True)) == draft


@pytest.mark.parametrize(
    ("requested", "is_admin", "queried"),
    [(None, False, "published"), (None, True, None), ("draft", True, "draft")],
)
def test_event_list_status_filter(requested, is_admin, queried):
    class Database:
        async def fetch(self, _query, status, *_args):
            self.status = status
            return []

    db = Database()
    asyncio.run(
        events.get_events(
            db=db, cache=FakeCache(), page=1, limit=50, status=requested, is_admin=is_admin
        )
    )

    assert db.status == queried


def test_visitor_asking_for_drafts_gets_an_empty_list():
    result = asyncio.run(
        events.get_events(
            db=None, cache=FakeCache(), page=1, limit=50, status="draft", is_admin=False
        )
    )

    assert result == []


def test_nul_character_is_rejected_before_reaching_postgresql():
    with pytest.raises(ValidationError):
        users.Registration(name="a\x00b", email="a@example.com", password="12345678")
