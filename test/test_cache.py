import asyncio
from datetime import datetime, timezone
from decimal import Decimal
import fnmatch

from fastapi.encoders import jsonable_encoder
from redis.exceptions import RedisError

import cache as cache_module
from cache import RedisCache
from routes import events, tickets


class MemoryRedis:
    def __init__(self):
        self.values = {}
        self.expirations = {}
        self.error = None

    def _raise_if_unavailable(self):
        if self.error is not None:
            raise self.error

    async def ping(self):
        self._raise_if_unavailable()
        return True

    async def get(self, key):
        self._raise_if_unavailable()
        return self.values.get(key)

    async def set(self, key, value, ex):
        self._raise_if_unavailable()
        self.values[key] = value
        self.expirations[key] = ex

    async def delete(self, *keys):
        self._raise_if_unavailable()
        deleted = 0
        for key in keys:
            deleted += self.values.pop(key, None) is not None
            self.expirations.pop(key, None)
        return deleted

    async def scan_iter(self, match, count):
        self._raise_if_unavailable()
        assert count == 100
        for key in list(self.values):
            if fnmatch.fnmatchcase(key, match):
                yield key

    async def aclose(self):
        self._raise_if_unavailable()


class FakeDatabase:
    def __init__(self):
        event_date = datetime(2030, 1, 1, tzinfo=timezone.utc)
        self.event = {
            "id": 8,
            "name": "Concert",
            "description": None,
            "location": "Paris",
            "event_date": event_date,
            "status": "published",
            "created_at": event_date,
        }
        self.ticket = {
            "id": 5,
            "event_id": 8,
            "name": "Standard",
            "price": Decimal("12.50"),
            "quantity_total": 100,
            "quantity_sold": 2,
        }
        self.event_list_calls = 0
        self.event_detail_calls = 0
        self.ticket_list_calls = 0
        self.ticket_detail_calls = 0

    async def fetch(self, query, *_args):
        if "FROM events" in query:
            self.event_list_calls += 1
            return [self.event]
        self.ticket_list_calls += 1
        return [self.ticket]

    async def fetchrow(self, query, *_args):
        if "FROM events" in query:
            self.event_detail_calls += 1
            return self.event
        self.ticket_detail_calls += 1
        return self.ticket


def test_cache_round_trips_json_and_invalidates_prefixes():
    redis = MemoryRedis()
    cache = RedisCache(redis)
    value = [{"id": 8, "price": Decimal("12.50")}]

    async def exercise():
        await cache.set("events:list:1", value, ttl_seconds=60)
        cached = await cache.get("events:list:1")
        ttl = redis.expirations["events:list:1"]
        await cache.invalidate_prefix("events:list:")
        return cached, ttl

    cached, ttl = asyncio.run(exercise())

    assert cached == [{"id": 8, "price": 12.5}]
    assert ttl == 60
    assert "events:list:1" not in redis.values


def test_cache_falls_back_when_redis_is_unavailable():
    redis = MemoryRedis()
    redis.error = RedisError("Redis unavailable")
    cache = RedisCache(redis)

    async def exercise():
        assert await cache.ping() is False
        assert await cache.get("events:list:1") is None
        await cache.set("events:list:1", [], ttl_seconds=60)
        await cache.invalidate_prefix("events:list:")
        await cache.close()

    asyncio.run(exercise())


def test_event_list_uses_database_when_redis_is_unavailable():
    db = FakeDatabase()
    redis = MemoryRedis()
    redis.error = RedisError("Redis unavailable")
    cache = RedisCache(redis)

    result = asyncio.run(
        events.get_events(
            db=db,
            cache=cache,
            page=1,
            limit=50,
            status="published",
            is_admin=False,
        )
    )

    assert result == [db.event]
    assert db.event_list_calls == 1


def test_cache_discards_invalid_json_entries():
    redis = MemoryRedis()
    redis.values["events:list:1"] = "not-json"
    cache = RedisCache(redis)

    assert asyncio.run(cache.get("events:list:1")) is None
    assert "events:list:1" not in redis.values


def test_create_cache_configures_all_sentinels(monkeypatch):
    instances = []
    redis_client = MemoryRedis()

    class FakeSentinel:
        def __init__(self, addresses, **options):
            self.addresses = addresses
            self.options = options
            self.master_name = None
            instances.append(self)

        def master_for(self, master_name):
            self.master_name = master_name
            return redis_client

    monkeypatch.setattr(cache_module, "Sentinel", FakeSentinel)
    monkeypatch.setenv(
        "REDIS_SENTINELS",
        "sentinel-a:26379,sentinel-b:26379,sentinel-c:26379",
    )
    monkeypatch.setenv("REDIS_MASTER_NAME", "concert-master")
    monkeypatch.setenv("REDIS_PASSWORD", "test-password")

    cache = cache_module.create_cache()

    assert cache._client is redis_client
    assert instances[0].addresses == [
        ("sentinel-a", 26379),
        ("sentinel-b", 26379),
        ("sentinel-c", 26379),
    ]
    assert instances[0].master_name == "concert-master"
    assert instances[0].options["password"] == "test-password"
    assert instances[0].options["sentinel_kwargs"]["password"] == "test-password"
    assert instances[0].options["decode_responses"] is True
    assert instances[0].options["socket_connect_timeout"] == 2


def test_event_list_and_detail_are_cached():
    db = FakeDatabase()
    redis = MemoryRedis()
    cache = RedisCache(redis)

    async def exercise():
        first_list = await events.get_events(
            db=db,
            cache=cache,
            page=1,
            limit=50,
            status="published",
            is_admin=False,
        )
        second_list = await events.get_events(
            db=db,
            cache=cache,
            page=1,
            limit=50,
            status="published",
            is_admin=False,
        )
        first_detail = await events.get_event(
            id=8, db=db, cache=cache, is_admin=False
        )
        second_detail = await events.get_event(
            id=8, db=db, cache=cache, is_admin=False
        )
        return first_list, second_list, first_detail, second_detail

    first_list, second_list, first_detail, second_detail = asyncio.run(exercise())

    assert jsonable_encoder(first_list) == second_list
    assert jsonable_encoder(first_detail) == second_detail
    assert db.event_list_calls == 1
    assert db.event_detail_calls == 1
    assert redis.expirations["events:list:1:50:published"] == 60
    assert redis.expirations["events:detail:8"] == 60


def test_ticket_list_and_detail_use_short_ttl():
    db = FakeDatabase()
    redis = MemoryRedis()
    cache = RedisCache(redis)

    async def exercise():
        first_list = await tickets.get_tickets(
            db=db,
            cache=cache,
            page=1,
            limit=50,
            event_id=8,
            is_admin=False,
        )
        second_list = await tickets.get_tickets(
            db=db,
            cache=cache,
            page=1,
            limit=50,
            event_id=8,
            is_admin=False,
        )
        first_detail = await tickets.get_ticket(
            id=5, db=db, cache=cache, is_admin=False
        )
        second_detail = await tickets.get_ticket(
            id=5, db=db, cache=cache, is_admin=False
        )
        return first_list, second_list, first_detail, second_detail

    first_list, second_list, first_detail, second_detail = asyncio.run(exercise())

    assert jsonable_encoder(first_list) == second_list
    assert jsonable_encoder(first_detail) == second_detail
    assert db.ticket_list_calls == 1
    assert db.ticket_detail_calls == 1
    assert redis.expirations["tickets:list:public:1:50:8"] == 5
    assert redis.expirations["tickets:detail:public:5"] == 5
