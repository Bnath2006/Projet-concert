from decimal import Decimal, ROUND_DOWN
import logging
from uuid import uuid4

import grpc
import asyncpg
from fastapi import APIRouter, Depends, HTTPException, Path, Query
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from botocore.exceptions import BotoCoreError, ClientError
from cache import RedisCache
from database import retry_database_operation
from routes.auth import AuthenticatedUser, get_current_user, require_admin
from routes.common import (
    MAX_POSTGRES_BIGINT,
    PUBLIC_EVENT_STATUS,
    get_cache,
    get_db,
    get_dispatcher,
    get_pagination,
)
from storage import get_pdf


import dispatcher_pb2


logger = logging.getLogger(__name__)

router = APIRouter()
JOB_STATUSES = {
    dispatcher_pb2.JOB_STATE_PENDING: "pending",
    dispatcher_pb2.JOB_STATE_PROCESSING: "processing",
    dispatcher_pb2.JOB_STATE_COMPLETED: "completed",
    dispatcher_pb2.JOB_STATE_FAILED: "failed",
}


async def _create_order_once(db, user_id, items, ticket_ids, request_id):
    async with db.acquire() as conn:
        async with conn.transaction():
            existing_order = await conn.fetchrow(
                """
                SELECT id, user_id, total, status, created_at
                FROM commandes
                WHERE api_request_id = $1
                """,
                request_id,
            )
            if existing_order is not None:
                if existing_order["user_id"] != user_id:
                    raise RuntimeError("La clé de reprise appartient à un autre utilisateur")
                return dict(existing_order)

            user = await conn.fetchrow(
                "SELECT id FROM users WHERE id = $1",
                user_id,
            )
            if user is None:
                raise HTTPException(status_code=404, detail="Utilisateur introuvable")

            locked_rows = await conn.fetch(
                """
                SELECT t.id, t.price, t.quantity_total, t.quantity_sold,
                       e.status AS event_status
                FROM tickets t
                JOIN events e ON e.id = t.event_id
                WHERE t.id = ANY($1::bigint[])
                ORDER BY t.id
                FOR UPDATE OF t
                """,
                ticket_ids,
            )
            if len(locked_rows) != len(items):
                raise HTTPException(
                    status_code=404,
                    detail="Un ou plusieurs tickets sont introuvables",
                )

            tickets_by_id = {row["id"]: row for row in locked_rows}
            total_cents = 0
            for item in items:
                ticket = tickets_by_id.get(item.ticket_id)
                if ticket is None:
                    raise HTTPException(
                        status_code=404,
                        detail="Un ou plusieurs tickets sont introuvables",
                    )

                if ticket["event_status"] != PUBLIC_EVENT_STATUS:
                    raise HTTPException(
                        status_code=409,
                        detail=f"Le ticket {item.ticket_id} n'est pas en vente",
                    )

                remaining = ticket["quantity_total"] - ticket["quantity_sold"]
                if remaining < item.quantity:
                    raise HTTPException(
                        status_code=409,
                        detail=f"Stock insuffisant pour le ticket {item.ticket_id}",
                    )
                total_cents += price_in_cents(ticket["price"]) * item.quantity

            if total_cents > 9999999999:
                raise HTTPException(
                    status_code=400,
                    detail="Le montant total dépasse la limite autorisée",
                )

            order = await conn.fetchrow(
                """
                INSERT INTO commandes (user_id, total, status, api_request_id)
                VALUES ($1, $2, 'pending', $3)
                RETURNING id, user_id, total, status, created_at
                """,
                user_id,
                Decimal(total_cents) / Decimal(100),
                request_id,
            )
            for item in items:
                ticket = tickets_by_id[item.ticket_id]
                await conn.execute(
                    """
                    UPDATE tickets
                    SET quantity_sold = quantity_sold + $1
                    WHERE id = $2
                    """,
                    item.quantity,
                    item.ticket_id,
                )
                await conn.execute(
                    """
                    INSERT INTO lignes_commande
                    (commande_id, ticket_id, quantity, unit_price)
                    VALUES ($1, $2, $3, $4)
                    """,
                    order["id"],
                    item.ticket_id,
                    item.quantity,
                    ticket["price"],
                )
            return dict(order)


class OrderItem(BaseModel):
    ticket_id: int = Field(ge=1, le=MAX_POSTGRES_BIGINT)
    quantity: int = Field(ge=1, le=10000)


class OrderCreate(BaseModel):
    items: list[OrderItem] = Field(min_length=1, max_length=100)


def ensure_order_access(order, current_user: AuthenticatedUser) -> None:
    if current_user.role != "admin" and order["user_id"] != current_user.id:
        raise HTTPException(status_code=404, detail="Commande introuvable")


def price_in_cents(price: Decimal) -> int:
    return int(
        (Decimal(price) * 100).quantize(
            Decimal("1"), rounding=ROUND_DOWN
        )
    )


@router.get("/")
async def get_orders(
    current_user: AuthenticatedUser = Depends(require_admin),
    db: asyncpg.Pool = Depends(get_db),
    page: int = Query(default=1, ge=1, le=1_000_000_000),
    limit: int = Query(default=50, ge=1, le=100),
):
    pagination = get_pagination(page, limit)

    rows = await db.fetch(
        """
        SELECT id, user_id, total, status, created_at
        FROM commandes
        ORDER BY created_at DESC
        LIMIT $1 OFFSET $2
        """,
        pagination["limit"],
        pagination["offset"],
    )

    return [dict(row) for row in rows]


@router.get("/mine")
async def get_user_orders(
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: asyncpg.Pool = Depends(get_db),
    page: int = Query(default=1, ge=1, le=1_000_000_000),
    limit: int = Query(default=50, ge=1, le=100),
):
    pagination = get_pagination(page, limit)

    rows = await db.fetch(
        """
        SELECT id, user_id, total, status, created_at
        FROM commandes
        WHERE user_id = $1
        ORDER BY created_at DESC
        LIMIT $2 OFFSET $3
        """,
        current_user.id,
        pagination["limit"],
        pagination["offset"],
    )

    return [dict(row) for row in rows]


@router.get("/{id}")
async def get_order(
    id: int = Path(ge=1, le=MAX_POSTGRES_BIGINT),
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: asyncpg.Pool = Depends(get_db),
):
    row = await db.fetchrow(
        """
        SELECT id, user_id, total, status, created_at
        FROM commandes
        WHERE id = $1
        """,
        id,
    )

    if row is None:
        raise HTTPException(status_code=404, detail="Commande introuvable")

    ensure_order_access(row, current_user)
    return dict(row)


def _stream_pdf(body):
    try:
        yield from body.iter_chunks(chunk_size=64 * 1024)
    finally:
        body.close()


@router.get("/{id}/ticket")
async def get_order_ticket(
    id: int = Path(ge=1, le=MAX_POSTGRES_BIGINT),
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: asyncpg.Pool = Depends(get_db),
    dispatcher=Depends(get_dispatcher),
):
    order = await db.fetchrow(
        "SELECT user_id, pdf_path FROM commandes WHERE id = $1",
        id,
    )
    if order is None:
        raise HTTPException(status_code=404, detail="Commande introuvable")
    ensure_order_access(order, current_user)

    pdf_path = order["pdf_path"]
    if pdf_path:
        try:
            pdf = await run_in_threadpool(get_pdf, pdf_path)
        except ClientError as error:
            error_code = error.response.get("Error", {}).get("Code")
            logger.exception("Lecture du PDF RustFS impossible pour la commande %s", id)
            if error_code in ("NoSuchKey", "NoSuchBucket", "404", "NotFound"):
                raise HTTPException(
                    status_code=502,
                    detail="Le PDF référencé est absent de RustFS",
                ) from error
            raise HTTPException(
                status_code=503,
                detail="Stockage RustFS indisponible",
            ) from error
        except BotoCoreError as error:
            logger.exception("Connexion RustFS impossible pour la commande %s", id)
            raise HTTPException(
                status_code=503,
                detail="Stockage RustFS indisponible",
            ) from error

        return StreamingResponse(
            _stream_pdf(pdf["Body"]),
            media_type="application/pdf",
            headers={
                "Content-Disposition": f'attachment; filename="ticket_order_{id}.pdf"',
                "Content-Length": str(pdf["ContentLength"]),
            },
        )

    try:
        job = await dispatcher.GetOrderJobStatus(
            dispatcher_pb2.GetOrderJobStatusRequest(order_id=id),
            timeout=3,
        )
    except grpc.aio.AioRpcError as error:
        if error.code() == grpc.StatusCode.NOT_FOUND:
            return JSONResponse(
                status_code=202,
                content={"status": "not_submitted"},
            )
        logger.error(
            "Statut du job indisponible pour la commande %s : %s",
            id,
            error.code(),
        )
        raise HTTPException(
            status_code=503,
            detail="Impossible de récupérer le statut du ticket",
        ) from error

    status = JOB_STATUSES.get(job.state, "unknown")
    status_code = 202 if status in ("pending", "processing") else 200
    return JSONResponse(
        status_code=status_code,
        content={
            "status": status,
            "job_id": job.job_id,
            "attempt": job.attempt,
            "error_message": job.error_message or None,
        },
    )


@router.post("/", status_code=201)
async def create_order(
    body: OrderCreate,
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: asyncpg.Pool = Depends(get_db),
    cache: RedisCache = Depends(get_cache),
):
    user_id = current_user.id
    items = body.items
    ticket_ids = [item.ticket_id for item in items]

    if len(set(ticket_ids)) != len(ticket_ids):
        raise HTTPException(
            status_code=400,
            detail="Chaque ticket ne peut appara\u00eetre qu\u2019une seule fois",
        )

    request_id = uuid4()
    order = await retry_database_operation(
        lambda: _create_order_once(
            db,
            user_id,
            items,
            ticket_ids,
            request_id,
        )
    )
    await cache.invalidate_prefix("tickets:")
    return order


@router.post("/{id}/pay")
async def pay_order(
    id: int = Path(ge=1, le=MAX_POSTGRES_BIGINT),
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: asyncpg.Pool = Depends(get_db),
    dispatcher=Depends(get_dispatcher),
):
    async def pay_order_once():
        async with db.acquire() as conn:
            async with conn.transaction():
                order = await conn.fetchrow(
                    """
                    SELECT id, user_id, total, status, created_at
                    FROM commandes
                    WHERE id = $1
                    FOR UPDATE
                    """,
                    id,
                )
                if order is None:
                    raise HTTPException(status_code=404, detail="Commande introuvable")
                ensure_order_access(order, current_user)
                if order["status"] == "pending":
                    order = await conn.fetchrow(
                        """
                        UPDATE commandes SET status = 'paid'
                        WHERE id = $1
                        RETURNING id, user_id, total, status, created_at
                        """,
                        id,
                    )
                elif order["status"] == "expired":
                    raise HTTPException(
                        status_code=409,
                        detail="Commande expirée : les billets ont été remis en vente",
                    )
                elif order["status"] != "paid":
                    raise HTTPException(status_code=409, detail="Commande non payable")
                return dict(order)

    order = await retry_database_operation(pay_order_once)
    job_id = None
    try:
        response = await dispatcher.SubmitJob(
            dispatcher_pb2.SubmitJobRequest(order_id=id),
            timeout=3,
        )
        job_id = response.job_id
    except grpc.aio.AioRpcError as error:
        logger.error("Dispatcher injoignable pour la commande %s : %s", id, error.code())

    return {**order, "job_id": job_id}
