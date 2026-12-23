import asyncio

import pytest

import database
import db as worker_db
from routes import orders
from routes.auth import AuthenticatedUser


class FakePool:
    def __init__(self):
        self.fetch_attempts = 0
        self.write_attempts = 0
        self.acquire_attempts = 0
        self.connection = object()

    async def fetch(self, query, *_args, **_kwargs):
        self.fetch_attempts += 1
        if self.fetch_attempts == 1:
            raise ConnectionResetError("primary changed")
        return [{"id": 1}]

    async def fetchrow(self, query, *_args, **_kwargs):
        self.write_attempts += 1
        raise ConnectionResetError("primary changed")

    async def acquire(self):
        self.acquire_attempts += 1
        if self.acquire_attempts == 1:
            raise ConnectionResetError("primary changed")
        return self.connection

    async def release(self, connection):
        assert connection is self.connection

    async def close(self):
        return None


class FakeCache:
    async def invalidate_prefix(self, prefix):
        assert prefix == "tickets:"


def test_api_retries_read_queries_after_a_connection_reset(monkeypatch):
    async def no_sleep(_delay):
        return None

    monkeypatch.setattr(database.asyncio, "sleep", no_sleep)
    pool = database.RetryingPool(FakePool())

    rows = asyncio.run(pool.fetch("SELECT id FROM events"))

    assert rows == [{"id": 1}]
    assert pool._pool.fetch_attempts == 2


def test_api_does_not_replay_write_queries_after_a_connection_reset():
    pool = database.RetryingPool(FakePool())

    try:
        asyncio.run(
            pool.fetchrow(
                "INSERT INTO events (name) VALUES ($1) RETURNING id",
                "test",
            )
        )
    except ConnectionResetError:
        pass
    else:
        raise AssertionError("Expected the interrupted write to surface")

    assert pool._pool.write_attempts == 1


def test_api_retries_acquiring_transaction_connections(monkeypatch):
    async def no_sleep(_delay):
        return None

    monkeypatch.setattr(database.asyncio, "sleep", no_sleep)
    pool = database.RetryingPool(FakePool())

    async def acquire_connection():
        async with pool.acquire() as connection:
            return connection

    assert asyncio.run(acquire_connection()) is pool._pool.connection
    assert pool._pool.acquire_attempts == 2


def test_worker_retries_database_connection_failures(monkeypatch):
    attempts = 0
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("PGHOST", "postgres-router")
    monkeypatch.setenv("PGDATABASE", "concert")
    monkeypatch.setenv("PGUSER", "concert")
    monkeypatch.setenv("PGPASSWORD", "test-password")

    def connect(*_args, **_kwargs):
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise worker_db.psycopg2.OperationalError("primary is switching")
        return FakeConnection()

    class FakeConnection:
        def close(self):
            return None

    monkeypatch.setattr(worker_db.psycopg2, "connect", connect)
    monkeypatch.setattr(worker_db.time, "sleep", lambda _delay: None)

    result = worker_db._run(lambda _connection: "done", tries=4)

    assert result == "done"
    assert attempts == 3


def test_order_retry_reuses_one_request_key_after_a_connection_reset(monkeypatch):
    async def no_sleep(_delay):
        return None

    request_ids = []

    async def fail_once(_db, _user_id, _items, _ticket_ids, request_id):
        request_ids.append(request_id)
        if len(request_ids) == 1:
            raise ConnectionResetError("connection lost after commit")
        return {"id": 41, "user_id": 10}

    monkeypatch.setattr(database.asyncio, "sleep", no_sleep)
    monkeypatch.setattr(orders, "_create_order_once", fail_once)

    result = asyncio.run(
        orders.create_order(
            body=orders.OrderCreate(
                items=[orders.OrderItem(ticket_id=7, quantity=1)]
            ),
            current_user=AuthenticatedUser(id=10, role="user"),
            db=object(),
            cache=FakeCache(),
        )
    )

    assert result == {"id": 41, "user_id": 10}
    assert len(request_ids) == 2
    assert request_ids[0] == request_ids[1]


def test_nested_retries_do_not_multiply_attempts(monkeypatch):
    async def no_sleep(_delay):
        return None

    class DownPool:
        attempts = 0

        async def acquire(self):
            self.attempts += 1
            raise ConnectionRefusedError("database down")

    monkeypatch.setattr(database.asyncio, "sleep", no_sleep)
    raw_pool = DownPool()
    pool = database.RetryingPool(raw_pool)

    async def transaction():
        async with pool.acquire():
            pass

    with pytest.raises(ConnectionRefusedError):
        asyncio.run(database.retry_database_operation(transaction))

    assert raw_pool.attempts == database.RETRY_ATTEMPTS


def test_retries_stop_before_the_proxy_timeout(monkeypatch):
    clock = [0.0]

    async def advance(delay):
        clock[0] += delay

    async def slow_failure():
        clock[0] += 5
        raise ConnectionRefusedError("database down")

    monkeypatch.setattr(database.asyncio, "sleep", advance)
    monkeypatch.setattr(database.time, "monotonic", lambda: clock[0])

    async def run():
        await database.retry_database_operation(slow_failure)

    # La boucle asyncio utilise aussi time.monotonic : on pilote la coroutine à la main.
    with pytest.raises(ConnectionRefusedError):
        run().send(None)

    assert clock[0] < 60
