from typing import Annotated

from fastapi import Request
from pydantic import AfterValidator

from cache import RedisCache

MAX_POSTGRES_BIGINT = 9223372036854775807
PUBLIC_EVENT_STATUS = "published"


def _reject_nul(value: str) -> str:
    if "\x00" in value:
        raise ValueError("Le caractère nul est interdit")
    return value


# PostgreSQL refuse le caractère nul dans un texte : on répond 422 au lieu de 500.
Text = Annotated[str, AfterValidator(_reject_nul)]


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