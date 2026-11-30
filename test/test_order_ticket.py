import asyncio
import json
from unittest.mock import Mock

import dispatcher_pb2
import grpc
import pytest
from fastapi import HTTPException

from routes import orders
from routes.auth import AuthenticatedUser


class FakeDatabase:
    def __init__(self, order):
        self.order = order

    async def fetchrow(self, *_args):
        return self.order


class FakeBody:
    def __init__(self, data):
        self.data = data
        self.closed = False

    def iter_chunks(self, chunk_size):
        assert chunk_size == 64 * 1024
        yield self.data

    def close(self):
        self.closed = True


class FakeDispatcher:
    def __init__(self, job):
        self.job = job
        self.request = None

    async def GetOrderJobStatus(self, request, timeout):
        self.request = request
        assert timeout == 3
        return self.job


class MissingJobDispatcher:
    async def GetOrderJobStatus(self, _request, timeout):
        assert timeout == 3
        raise grpc.aio.AioRpcError(
            grpc.StatusCode.NOT_FOUND,
            initial_metadata=(),
            trailing_metadata=(),
            details="No job for order",
        )


def test_get_order_ticket_streams_pdf_from_rustfs(monkeypatch):
    data = b"%PDF-1.4 ticket"
    body = FakeBody(data)
    get_pdf = Mock(return_value={"Body": body, "ContentLength": len(data)})
    monkeypatch.setattr(orders, "get_pdf", get_pdf)
    dispatcher = Mock()

    response = asyncio.run(
        orders.get_order_ticket(
            id=42,
            current_user=AuthenticatedUser(id=7, role="user"),
            db=FakeDatabase({"user_id": 7, "pdf_path": "tickets/order_42.pdf"}),
            dispatcher=dispatcher,
        )
    )
    downloaded = asyncio.run(_read_stream(response))

    assert downloaded == data
    assert response.status_code == 200
    assert response.media_type == "application/pdf"
    assert response.headers["content-disposition"] == (
        'attachment; filename="ticket_order_42.pdf"'
    )
    assert body.closed
    get_pdf.assert_called_once_with("tickets/order_42.pdf")
    dispatcher.GetOrderJobStatus.assert_not_called()


def test_get_order_ticket_returns_pending_job_status():
    job = dispatcher_pb2.JobStatus(
        job_id="job-42",
        state=dispatcher_pb2.JOB_STATE_PENDING,
        attempt=1,
    )
    dispatcher = FakeDispatcher(job)

    response = asyncio.run(
        orders.get_order_ticket(
            id=42,
            current_user=AuthenticatedUser(id=7, role="user"),
            db=FakeDatabase({"user_id": 7, "pdf_path": None}),
            dispatcher=dispatcher,
        )
    )

    assert response.status_code == 202
    assert json.loads(response.body) == {
        "status": "pending",
        "job_id": "job-42",
        "attempt": 1,
        "error_message": None,
    }
    assert dispatcher.request.order_id == 42


def test_get_order_ticket_reports_when_no_job_was_submitted():
    response = asyncio.run(
        orders.get_order_ticket(
            id=42,
            current_user=AuthenticatedUser(id=7, role="user"),
            db=FakeDatabase({"user_id": 7, "pdf_path": None}),
            dispatcher=MissingJobDispatcher(),
        )
    )

    assert response.status_code == 202
    assert json.loads(response.body) == {"status": "not_submitted"}


def test_get_order_ticket_reports_missing_order():
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            orders.get_order_ticket(
                id=42,
                current_user=AuthenticatedUser(id=7, role="user"),
                db=FakeDatabase(None),
                dispatcher=Mock(),
            )
        )

    assert exc.value.status_code == 404


def test_get_order_ticket_hides_another_users_order():
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            orders.get_order_ticket(
                id=42,
                current_user=AuthenticatedUser(id=7, role="user"),
                db=FakeDatabase({"user_id": 99, "pdf_path": None}),
                dispatcher=Mock(),
            )
        )

    assert exc.value.status_code == 404


async def _read_stream(response):
    return b"".join([chunk async for chunk in response.body_iterator])
