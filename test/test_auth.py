import asyncio
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import jwt
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from routes import auth
from routes.common import get_cache, get_db
from routes import events, orders, tickets, users


class AsyncContext:
    def __init__(self, value):
        self.value = value

    async def __aenter__(self):
        return self.value

    async def __aexit__(self, *_args):
        return False


class FakeCache:
    def __init__(self):
        self.values = {}
        self.invalidated_keys = []
        self.invalidated_prefixes = []

    async def get(self, key):
        return self.values.get(key)

    async def set(self, key, value, _ttl_seconds):
        self.values[key] = value

    async def invalidate(self, *keys):
        self.invalidated_keys.extend(keys)
        for key in keys:
            self.values.pop(key, None)

    async def invalidate_prefix(self, prefix):
        self.invalidated_prefixes.append(prefix)
        for key in list(self.values):
            if key.startswith(prefix):
                del self.values[key]


class FakeConnection:
    def __init__(self, db):
        self.db = db

    def transaction(self):
        return AsyncContext(self)

    async def fetchrow(self, query, *args):
        if "WHERE api_request_id" in query:
            return None
        if "INSERT INTO commandes" in query:
            self.db.created_user_id = args[0]
            return {
                "id": 41,
                "user_id": args[0],
                "total": Decimal("12.50"),
                "status": "pending",
                "created_at": None,
            }
        return {"id": args[0]}

    async def fetch(self, query, *args):
        if "FROM tickets" in query:
            return [{
                "id": 7,
                "price": Decimal("12.50"),
                "quantity_total": 10,
                "quantity_sold": 0,
                "event_status": "published",
            }]
        return []

    async def execute(self, *_args):
        return "UPDATE 1"


class FakeDatabase:
    def __init__(self):
        self.created_user_id = None
        self.last_fetch_args = None
        self.registered_user = None
        self.cache = FakeCache()

    def acquire(self):
        return AsyncContext(FakeConnection(self))

    async def fetchrow(self, query, *args):
        if "INSERT INTO users" in query:
            self.registered_user = {
                "id": 10,
                "name": args[0],
                "email": args[1],
                "role": "user",
                "created_at": None,
                "password_hash": args[2],
            }
            return {
                key: value
                for key, value in self.registered_user.items()
                if key != "password_hash"
            }
        if "WHERE email = $1" in query:
            if self.registered_user and self.registered_user["email"] == args[0]:
                return self.registered_user
            return None
        if "SELECT id, role FROM users" in query:
            role = (
                self.registered_user["role"]
                if self.registered_user and args[0] == self.registered_user["id"]
                else "admin" if args[0] == 99 else "user"
            )
            return {"id": args[0], "role": role}
        if "INSERT INTO events" in query:
            return {
                "id": 5,
                "name": args[0],
                "description": args[1],
                "location": args[2],
                "event_date": args[3],
                "status": args[4],
                "created_at": None,
            }
        if "UPDATE events" in query:
            return {
                "id": args[5],
                "name": args[0],
                "description": args[1],
                "location": args[2],
                "event_date": args[3],
                "status": args[4],
                "created_at": None,
            }
        if "FROM commandes" in query:
            return {
                "id": args[0],
                "user_id": 99,
                "total": Decimal("12.50"),
                "status": "pending",
                "created_at": None,
            }
        return None

    async def fetch(self, query, *args):
        self.last_fetch_args = (query, args)
        return []


def build_client(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "test-secret-with-more-than-32-bytes")
    db = FakeDatabase()
    app = FastAPI()
    app.include_router(events.router, prefix="/events")
    app.include_router(tickets.router, prefix="/tickets")
    app.include_router(orders.router, prefix="/orders")
    app.include_router(users.router, prefix="/users")
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[get_cache] = lambda: db.cache
    return app, db


async def asgi_request(app, method, target, headers=None, body=None):
    path, _, query = target.partition("?")
    request_body = json.dumps(body).encode("utf-8") if body is not None else b""
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": query.encode("ascii"),
        "root_path": "",
        "headers": [
            (name.lower().encode("latin-1"), value.encode("latin-1"))
            for name, value in (headers or {}).items()
        ] + (
            [(b"content-type", b"application/json")]
            if body is not None
            else []
        ),
        "client": ("testclient", 123),
        "server": ("testserver", 80),
    }
    messages = []
    request_sent = False

    async def receive():
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {
                "type": "http.request",
                "body": request_body,
                "more_body": False,
            }
        return {"type": "http.disconnect"}

    async def send(message):
        messages.append(message)

    await app(scope, receive, send)
    response = next(message for message in messages if message["type"] == "http.response.start")
    response_body = b"".join(
        message.get("body", b"")
        for message in messages
        if message["type"] == "http.response.body"
    )
    return response["status"], json.loads(response_body) if response_body else None


def token(user_id, role):
    return auth.create_access_token(user_id, role)


@pytest.mark.parametrize(("user_id", "role", "status"), [(None, None, 401), (10, "user", 403), (99, "admin", 200)])
def test_users_list_requires_admin(monkeypatch, user_id, role, status):
    app, _ = build_client(monkeypatch)
    try:
        headers = (
            {"Authorization": f"Bearer {token(user_id, role)}"}
            if user_id is not None
            else {}
        )
        actual_status, _ = asyncio.run(
            asgi_request(app, "GET", "/users/", headers=headers)
        )
        assert actual_status == status
    finally:
        app.dependency_overrides.clear()


def test_admin_only_order_list_and_event_writes(monkeypatch):
    app, db = build_client(monkeypatch)
    user_headers = {"Authorization": f"Bearer {token(10, 'user')}"}
    admin_headers = {"Authorization": f"Bearer {token(99, 'admin')}"}
    try:
        assert asyncio.run(
            asgi_request(app, "GET", "/orders/", headers=user_headers)
        )[0] == 403
        assert asyncio.run(
            asgi_request(app, "GET", "/orders/", headers=admin_headers)
        )[0] == 200
        payload = {
            "name": "Concert test",
            "event_date": "2027-01-15T20:00:00+01:00",
        }
        assert asyncio.run(
            asgi_request(app, "POST", "/events/", body=payload)
        )[0] == 401
        assert asyncio.run(
            asgi_request(app, "POST", "/events/", headers=user_headers, body=payload)
        )[0] == 403
        created_event = asyncio.run(
            asgi_request(app, "POST", "/events/", headers=admin_headers, body=payload)
        )
        assert created_event[0] == 201
        assert "events:list:" in db.cache.invalidated_prefixes

        updated_event = asyncio.run(
            asgi_request(
                app,
                "PUT",
                "/events/5",
                headers=admin_headers,
                body={
                    **payload,
                    "description": None,
                    "location": None,
                    "status": "published",
                },
            )
        )
        assert updated_event[0] == 200
        assert "events:detail:5" in db.cache.invalidated_keys
        assert db.cache.invalidated_prefixes.count("events:list:") == 2
    finally:
        app.dependency_overrides.clear()


def test_order_creation_uses_authenticated_user_not_request_user_id(monkeypatch):
    app, db = build_client(monkeypatch)
    headers = {"Authorization": f"Bearer {token(10, 'user')}"}
    try:
        status, response = asyncio.run(
            asgi_request(
                app,
                "POST",
                "/orders/",
                headers=headers,
                body={"user_id": 99, "items": [{"ticket_id": 7, "quantity": 1}]},
            )
        )
        assert status == 201
        assert response["user_id"] == 10
        assert db.created_user_id == 10
        assert "tickets:" in db.cache.invalidated_prefixes
    finally:
        app.dependency_overrides.clear()


def test_user_cannot_access_another_users_order(monkeypatch):
    app, _ = build_client(monkeypatch)
    headers = {"Authorization": f"Bearer {token(10, 'user')}"}
    try:
        assert asyncio.run(
            asgi_request(app, "GET", "/orders/41", headers=headers)
        )[0] == 404
    finally:
        app.dependency_overrides.clear()


def test_order_history_is_scoped_to_authenticated_user(monkeypatch):
    app, db = build_client(monkeypatch)
    headers = {"Authorization": f"Bearer {token(10, 'user')}"}
    try:
        status, _ = asyncio.run(
            asgi_request(app, "GET", "/orders/mine", headers=headers)
        )
        assert status == 200
        assert db.last_fetch_args[1][0] == 10
    finally:
        app.dependency_overrides.clear()


def test_registration_and_login_issue_usable_jwts(monkeypatch):
    app, _ = build_client(monkeypatch)
    try:
        status, registration = asyncio.run(
            asgi_request(
                app,
                "POST",
                "/users/register",
                body={
                    "name": "Test User",
                    "email": "Test@example.com",
                    "password": "valid-password",
                },
            )
        )
        assert status == 201
        assert registration["user"]["role"] == "user"
        assert asyncio.run(
            asgi_request(
                app,
                "GET",
                "/orders/mine",
                headers={"Authorization": f"Bearer {registration['access_token']}"},
            )
        )[0] == 200

        status, login = asyncio.run(
            asgi_request(
                app,
                "POST",
                "/users/login",
                body={"email": "test@example.com", "password": "valid-password"},
            )
        )
        assert status == 200
        assert login["user"]["id"] == registration["user"]["id"]
        assert login["access_token"]
    finally:
        app.dependency_overrides.clear()


def test_current_user_rejects_token_when_database_role_changed(monkeypatch):
    monkeypatch.setenv("JWT_SECRET", "test-secret-with-more-than-32-bytes")

    class ChangedRoleDatabase:
        async def fetchrow(self, *_args):
            return {"id": 10, "role": "admin"}

    credentials = HTTPAuthorizationCredentials(
        scheme="Bearer",
        credentials=token(10, "user"),
    )
    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            auth.get_current_user(
                credentials=credentials,
                db=ChangedRoleDatabase(),
            )
        )
    assert getattr(exc.value, "status_code", None) == 401


def test_current_user_rejects_expired_token(monkeypatch):
    secret = "test-secret-with-more-than-32-bytes"
    monkeypatch.setenv("JWT_SECRET", secret)
    now = datetime.now(timezone.utc)
    expired_token = jwt.encode(
        {
            "sub": "10",
            "role": "user",
            "iat": now - timedelta(hours=2),
            "exp": now - timedelta(hours=1),
        },
        secret,
        algorithm="HS256",
    )

    with pytest.raises(HTTPException) as exc:
        asyncio.run(
            auth.get_current_user(
                credentials=HTTPAuthorizationCredentials(
                    scheme="Bearer",
                    credentials=expired_token,
                ),
                db=FakeDatabase(),
            )
        )
    assert exc.value.status_code == 401
