from datetime import datetime
from typing import Optional
from uuid import uuid4

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field

from cache import RedisCache
from database import retry_database_operation
from routes.auth import AuthenticatedUser, is_admin_viewer, require_admin
from routes.common import (
    MAX_POSTGRES_BIGINT,
    PUBLIC_EVENT_STATUS,
    Text,
    get_cache,
    get_db,
    get_pagination,
)

router = APIRouter()
EVENT_CACHE_TTL = 60


class EventCreate(BaseModel):
    name: Text = Field(min_length=1, max_length=255)
    description: Optional[Text] = None
    location: Optional[Text] = Field(default=None, max_length=255)
    event_date: datetime
    status: Text = Field(default="draft", min_length=1, max_length=30)


class EventUpdate(BaseModel):
    name: Text = Field(min_length=1, max_length=255)
    description: Optional[Text]
    location: Optional[Text] = Field(max_length=255)
    event_date: datetime
    status: Text = Field(min_length=1, max_length=30)


def ensure_event_visible(event, is_admin: bool) -> None:
    if not is_admin and event["status"] != PUBLIC_EVENT_STATUS:
        raise HTTPException(status_code=404, detail="Événement introuvable")


@router.get("/")
async def get_events(
    db: asyncpg.Pool = Depends(get_db),
    cache: RedisCache = Depends(get_cache),
    page: int = Query(default=1, ge=1, le=1_000_000_000),
    limit: int = Query(default=50, ge=1, le=100),
    status: Optional[Text] = Query(default=None, min_length=1, max_length=30),
    is_admin: bool = Depends(is_admin_viewer),
):
    # Seuls les administrateurs voient les brouillons et les autres statuts.
    if not is_admin:
        if status not in (None, PUBLIC_EVENT_STATUS):
            return []
        status = PUBLIC_EVENT_STATUS

    cache_key = f"events:list:{page}:{limit}:{status or ''}"
    cached = await cache.get(cache_key)
    if cached is not None:
        return cached

    pagination = get_pagination(page, limit)

    rows = await db.fetch(
        """
        SELECT id, name, description, location, event_date, status, created_at
        FROM events
        WHERE ($1::varchar IS NULL OR status = $1)
        ORDER BY event_date ASC
        LIMIT $2 OFFSET $3
        """,
        status,
        pagination["limit"],
        pagination["offset"],
    )

    result = [dict(row) for row in rows]
    await cache.set(cache_key, result, EVENT_CACHE_TTL)
    return result


@router.get("/{id}")
async def get_event(
    id: int = Path(ge=1, le=MAX_POSTGRES_BIGINT),
    db: asyncpg.Pool = Depends(get_db),
    cache: RedisCache = Depends(get_cache),
    is_admin: bool = Depends(is_admin_viewer),
):
    cache_key = f"events:detail:{id}"
    cached = await cache.get(cache_key)
    if cached is not None:
        ensure_event_visible(cached, is_admin)
        return cached

    row = await db.fetchrow(
        """
        SELECT id, name, description, location, event_date, status, created_at
        FROM events
        WHERE id = $1
        """,
        id,
    )

    if row is None:
        raise HTTPException(status_code=404, detail="Événement introuvable")

    result = dict(row)
    await cache.set(cache_key, result, EVENT_CACHE_TTL)
    ensure_event_visible(result, is_admin)
    return result


@router.post("/", status_code=201)
async def create_event(
    body: EventCreate,
    current_user: AuthenticatedUser = Depends(require_admin),
    db: asyncpg.Pool = Depends(get_db),
    cache: RedisCache = Depends(get_cache),
):
    request_id = uuid4()

    async def create_event_once():
        row = await db.fetchrow(
            """
            SELECT id, name, description, location, event_date, status, created_at
            FROM events
            WHERE api_request_id = $1
            """,
            request_id,
        )
        if row is not None:
            return row
        return await db.fetchrow(
            """
            INSERT INTO events
                (name, description, location, event_date, status, api_request_id)
            VALUES ($1, $2, $3, $4, $5, $6)
            RETURNING id, name, description, location, event_date, status, created_at
            """,
            body.name,
            body.description,
            body.location,
            body.event_date,
            body.status,
            request_id,
        )

    row = await retry_database_operation(create_event_once)
    await cache.invalidate_prefix("events:list:")
    return dict(row)


@router.put("/{id}")
async def update_event(
    body: EventUpdate,
    id: int = Path(ge=1, le=MAX_POSTGRES_BIGINT),
    current_user: AuthenticatedUser = Depends(require_admin),
    db: asyncpg.Pool = Depends(get_db),
    cache: RedisCache = Depends(get_cache),
):
    row = await retry_database_operation(
        lambda: db.fetchrow(
            """
            UPDATE events
            SET name = $1, description = $2, location = $3,
                event_date = $4, status = $5
            WHERE id = $6
            RETURNING id, name, description, location, event_date, status, created_at
            """,
            body.name,
            body.description,
            body.location,
            body.event_date,
            body.status,
            id,
        )
    )

    if row is None:
        raise HTTPException(status_code=404, detail="Événement introuvable")

    await cache.invalidate(f"events:detail:{id}")
    await cache.invalidate_prefix("events:list:")
    await cache.invalidate_prefix("tickets:")
    return dict(row)