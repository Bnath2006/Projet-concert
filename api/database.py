import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import asyncpg

logger = logging.getLogger(__name__)

RETRY_ATTEMPTS = 20
RETRY_BASE_DELAY_SECONDS = 0.5
RETRY_MAX_DELAY_SECONDS = 2
TRANSIENT_SQLSTATES = {"57P01", "57P02", "57P03", "25006"}


def is_transient_database_error(error: Exception) -> bool:
    if isinstance(
        error,
        (
            asyncpg.PostgresConnectionError,
            asyncpg.InterfaceError,
            ConnectionError,
            OSError,
        ),
    ):
        return True

    return (
        isinstance(error, asyncpg.PostgresError)
        and error.sqlstate in TRANSIENT_SQLSTATES
    )


async def retry_database_operation(
    operation: Callable[[], Awaitable[Any]],
    *,
    attempts: int = RETRY_ATTEMPTS,
    base_delay: float = RETRY_BASE_DELAY_SECONDS,
    max_delay: float = RETRY_MAX_DELAY_SECONDS,
) -> Any:
    if attempts < 1:
        raise ValueError("attempts must be at least one")

    for attempt in range(1, attempts + 1):
        try:
            return await operation()
        except Exception as error:
            if attempt == attempts or not is_transient_database_error(error):
                raise

            delay = min(base_delay * (2 ** (attempt - 1)), max_delay)
            logger.warning(
                "PostgreSQL indisponible (%s), nouvel essai %s/%s dans %.1f s",
                error,
                attempt + 1,
                attempts,
                delay,
            )
            await asyncio.sleep(delay)


def _is_read_query(query: str) -> bool:
    statement = query.lstrip().split(None, 1)
    return bool(statement) and statement[0].lower() == "select"


class _RetryingAcquire:
    def __init__(self, pool: asyncpg.Pool):
        self._pool = pool
        self._connection = None

    async def __aenter__(self):
        self._connection = await retry_database_operation(
            lambda: self._pool.acquire()
        )
        return self._connection

    async def __aexit__(self, exc_type, exc_value, traceback):
        await self._pool.release(self._connection)


class RetryingPool:
    def __init__(self, pool: asyncpg.Pool):
        self._pool = pool

    async def fetch(self, query: str, *args, **kwargs):
        operation = lambda: self._pool.fetch(query, *args, **kwargs)
        if _is_read_query(query):
            return await retry_database_operation(operation)
        return await operation()

    async def fetchrow(self, query: str, *args, **kwargs):
        operation = lambda: self._pool.fetchrow(query, *args, **kwargs)
        if _is_read_query(query):
            return await retry_database_operation(operation)
        return await operation()

    def acquire(self):
        return _RetryingAcquire(self._pool)

    async def close(self):
        await self._pool.close()


async def create_retrying_pool(**options) -> RetryingPool:
    pool = await retry_database_operation(
        lambda: asyncpg.create_pool(**options)
    )
    return RetryingPool(pool)


async def apply_migration(pool: RetryingPool, sql: str) -> None:
    async def execute_migration():
        async with pool.acquire() as connection:
            await connection.execute(sql)

    await retry_database_operation(execute_migration)
