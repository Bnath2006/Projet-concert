from fastapi import Request

from cache import RedisCache

MAX_POSTGRES_BIGINT = 9223372036854775807


async def get_db(request: Request):
    return request.app.state.db


def get_pagination(page: int | None = None, limit: int | None = None):
    page_size = limit if limit is not None else 50
    current_page = page if page is not None else 1

    return {
        "limit": page_size,
        "offset": (current_page - 1) * page_size,
    }

async def get_dispatcher(request: Request):
    return request.app.state.dispatcher


async def get_cache(request: Request) -> RedisCache:
    return request.app.state.cache