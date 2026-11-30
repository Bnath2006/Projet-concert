import json
import logging
import os
from typing import Any

from fastapi.encoders import jsonable_encoder
from redis.asyncio import Redis
from redis.asyncio.sentinel import Sentinel
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)
REDIS_FAILURES = (RedisError, OSError)
DEFAULT_SENTINELS = "redis-sentinel-1:26379,redis-sentinel-2:26379,redis-sentinel-3:26379"


class RedisCache:
    def __init__(self, client: Redis):
        self._client = client

    async def ping(self) -> bool:
        try:
            await self._client.ping()
        except REDIS_FAILURES as error:
            logger.warning(
                "Redis indisponible; l'API utilisera PostgreSQL : %s",
                error,
            )
            return False
        return True

    async def get(self, key: str) -> Any | None:
        try:
            value = await self._client.get(key)
        except REDIS_FAILURES as error:
            logger.warning(
                "Lecture du cache Redis impossible (%s) : %s",
                key,
                error,
            )
            return None

        if value is None:
            return None

        try:
            return json.loads(value)
        except (json.JSONDecodeError, UnicodeDecodeError):
            logger.warning("Entrée JSON invalide dans le cache Redis : %s", key)
            await self.invalidate(key)
            return None

    async def set(self, key: str, value: Any, ttl_seconds: int) -> None:
        if ttl_seconds < 1:
            raise ValueError("ttl_seconds must be at least one")

        encoded = json.dumps(jsonable_encoder(value), separators=(",", ":"))
        try:
            await self._client.set(key, encoded, ex=ttl_seconds)
        except REDIS_FAILURES as error:
            logger.warning(
                "Écriture du cache Redis impossible (%s) : %s",
                key,
                error,
            )

    async def invalidate(self, *keys: str) -> None:
        if not keys:
            return

        try:
            await self._client.delete(*keys)
        except REDIS_FAILURES as error:
            logger.warning("Invalidation du cache Redis impossible : %s", error)

    async def invalidate_prefix(self, prefix: str) -> None:
        batch = []
        try:
            async for key in self._client.scan_iter(match=f"{prefix}*", count=100):
                batch.append(key)
                if len(batch) == 100:
                    await self._client.delete(*batch)
                    batch.clear()
            if batch:
                await self._client.delete(*batch)
        except REDIS_FAILURES as error:
            logger.warning(
                "Invalidation du cache Redis pour le préfixe %s impossible : %s",
                prefix,
                error,
            )

    async def close(self) -> None:
        try:
            await self._client.aclose()
        except REDIS_FAILURES as error:
            logger.warning("Fermeture de la connexion Redis impossible : %s", error)


def _parse_sentinels(value: str) -> list[tuple[str, int]]:
    addresses = []
    for entry in value.split(","):
        host, separator, port_text = entry.strip().rpartition(":")
        if not separator or not host:
            raise ValueError(f"Adresse Sentinel invalide : {entry!r}")
        try:
            port = int(port_text)
        except ValueError as error:
            raise ValueError(f"Port Sentinel invalide : {entry!r}") from error
        if not 1 <= port <= 65535:
            raise ValueError(f"Port Sentinel hors limites : {entry!r}")
        addresses.append((host, port))
    return addresses


def create_cache() -> RedisCache:
    password = os.getenv("REDIS_PASSWORD")
    connection_options: dict[str, Any] = {
        "decode_responses": True,
        "socket_timeout": 1,
        "socket_connect_timeout": 2,
    }
    sentinel_options: dict[str, Any] = {
        "decode_responses": True,
        "socket_timeout": 1,
        "socket_connect_timeout": 2,
    }
    if password:
        connection_options["password"] = password
        sentinel_options["password"] = password

    sentinel = Sentinel(
        _parse_sentinels(os.getenv("REDIS_SENTINELS", DEFAULT_SENTINELS)),
        sentinel_kwargs=sentinel_options,
        **connection_options,
    )
    client = sentinel.master_for(
        os.getenv("REDIS_MASTER_NAME", "concert-master")
    )
    return RedisCache(client)
