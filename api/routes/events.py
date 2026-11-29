from datetime import datetime
from typing import Optional
from uuid import uuid4

import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import BaseModel, Field

from database import retry_database_operation
from routes.auth import AuthenticatedUser, require_admin
from routes.common import MAX_POSTGRES_BIGINT, get_db, get_pagination

router = APIRouter()


class EventCreate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: Optional[str] = None
    location: Optional[str] = Field(default=None, max_length=255)
    event_date: datetime
    status: str = Field(default="draft", min_length=1, max_length=30)


class EventUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=255)
    description: Optional[str]
    location: Optional[str] = Field(max_length=255)
    event_date: datetime
    status: str = Field(min_length=1, max_length=30)


@router.get("/")
async def get_events(
    db: asyncpg.Pool = Depends(get_db),
    page: int = Query(default=1, ge=1, le=1_000_000_000),
    limit: int = Query(default=50, ge=1, le=100),
    status: Optional[str] = Query(default=None, min_length=1, max_length=30),
):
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

    return [dict(row) for row in rows]


@router.get("/{id}")
async def get_event(
    id: int = Path(ge=1, le=MAX_POSTGRES_BIGINT),
    db: asyncpg.Pool = Depends(get_db),
):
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

    return dict(row)


@router.post("/", status_code=201)
async def create_event(
    body: EventCreate,
    current_user: AuthenticatedUser = Depends(require_admin),
    db: asyncpg.Pool = Depends(get_db),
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
    return dict(row)


@router.put("/{id}")
async def update_event(
    body: EventUpdate,
    id: int = Path(ge=1, le=MAX_POSTGRES_BIGINT),
    current_user: AuthenticatedUser = Depends(require_admin),
    db: asyncpg.Pool = Depends(get_db),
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

    return dict(row)