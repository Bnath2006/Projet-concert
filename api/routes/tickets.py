import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Path, Query

from cache import RedisCache
from routes.auth import is_admin_viewer
from routes.common import (
    MAX_POSTGRES_BIGINT,
    PUBLIC_EVENT_STATUS,
    get_cache,
    get_db,
    get_pagination,
)

router = APIRouter()
TICKET_CACHE_TTL = 5


@router.get("/")
async def get_tickets(
    db: asyncpg.Pool = Depends(get_db),
    cache: RedisCache = Depends(get_cache),
    page: int = Query(default=1, ge=1, le=1_000_000_000),
    limit: int = Query(default=50, ge=1, le=100),
    event_id: int | None = Query(
        default=None,
        ge=1,
        le=MAX_POSTGRES_BIGINT,
    ),
    is_admin: bool = Depends(is_admin_viewer),
):
    scope = "admin" if is_admin else "public"
    cache_key = f"tickets:list:{scope}:{page}:{limit}:{event_id or ''}"
    cached = await cache.get(cache_key)
    if cached is not None:
        return cached

    pagination = get_pagination(page, limit)

    rows = await db.fetch(
        """
        SELECT t.id, t.event_id, t.name, t.price, t.quantity_total, t.quantity_sold
        FROM tickets t
        JOIN events e ON e.id = t.event_id
        WHERE ($1::bigint IS NULL OR t.event_id = $1)
          AND ($4::boolean OR e.status = $5)
        ORDER BY t.id ASC
        LIMIT $2 OFFSET $3
        """,
        event_id,
        pagination["limit"],
        pagination["offset"],
        is_admin,
        PUBLIC_EVENT_STATUS,
    )

    result = [dict(row) for row in rows]
    await cache.set(cache_key, result, TICKET_CACHE_TTL)
    return result


@router.get("/{id}")
async def get_ticket(
    id: int = Path(ge=1, le=MAX_POSTGRES_BIGINT),
    db: asyncpg.Pool = Depends(get_db),
    cache: RedisCache = Depends(get_cache),
    is_admin: bool = Depends(is_admin_viewer),
):
    scope = "admin" if is_admin else "public"
    cache_key = f"tickets:detail:{scope}:{id}"
    cached = await cache.get(cache_key)
    if cached is not None:
        return cached

    row = await db.fetchrow(
        """
        SELECT t.id, t.event_id, t.name, t.price, t.quantity_total, t.quantity_sold
        FROM tickets t
        JOIN events e ON e.id = t.event_id
        WHERE t.id = $1 AND ($2::boolean OR e.status = $3)
        """,
        id,
        is_admin,
        PUBLIC_EVENT_STATUS,
    )

    if row is None:
        raise HTTPException(status_code=404, detail="Ticket introuvable")

    result = dict(row)
    await cache.set(cache_key, result, TICKET_CACHE_TTL)
    return result