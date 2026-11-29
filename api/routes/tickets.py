import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Path, Query

from routes.common import MAX_POSTGRES_BIGINT, get_db, get_pagination

router = APIRouter()


@router.get("/")
async def get_tickets(
    db: asyncpg.Pool = Depends(get_db),
    page: int = Query(default=1, ge=1, le=1_000_000_000),
    limit: int = Query(default=50, ge=1, le=100),
    event_id: int | None = Query(
        default=None,
        ge=1,
        le=MAX_POSTGRES_BIGINT,
    ),
):
    pagination = get_pagination(page, limit)

    rows = await db.fetch(
        """
        SELECT id, event_id, name, price, quantity_total, quantity_sold
        FROM tickets
        WHERE ($1::bigint IS NULL OR event_id = $1)
        ORDER BY id ASC
        LIMIT $2 OFFSET $3
        """,
        event_id,
        pagination["limit"],
        pagination["offset"],
    )

    return [dict(row) for row in rows]


@router.get("/{id}")
async def get_ticket(
    id: int = Path(ge=1, le=MAX_POSTGRES_BIGINT),
    db: asyncpg.Pool = Depends(get_db),
):
    row = await db.fetchrow(
        """
        SELECT id, event_id, name, price, quantity_total, quantity_sold
        FROM tickets
        WHERE id = $1
        """,
        id,
    )

    if row is None:
        raise HTTPException(status_code=404, detail="Ticket introuvable")

    return dict(row)