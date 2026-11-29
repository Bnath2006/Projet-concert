import asyncio
import logging

import asyncpg
import grpc

import dispatcher_pb2

logger = logging.getLogger(__name__)

RECOVERY_INTERVAL_SECONDS = 30
RECOVERY_BATCH_SIZE = 100


async def submit_paid_orders_without_pdfs(db, dispatcher) -> int:
    last_order_id = 0
    submitted = 0

    while True:
        rows = await db.fetch(
            """
            SELECT id
            FROM commandes
            WHERE status = 'paid'
              AND pdf_path IS NULL
              AND id > $1
            ORDER BY id ASC
            LIMIT $2
            """,
            last_order_id,
            RECOVERY_BATCH_SIZE,
        )
        if not rows:
            return submitted

        for row in rows:
            order_id = row["id"]
            try:
                await dispatcher.SubmitJob(
                    dispatcher_pb2.SubmitJobRequest(order_id=order_id),
                    timeout=3,
                )
                submitted += 1
            except grpc.aio.AioRpcError as error:
                logger.warning(
                    "Rattrapage du job de la commande %s impossible : %s",
                    order_id,
                    error.code(),
                )
                if error.code() == grpc.StatusCode.UNAVAILABLE:
                    return submitted

        last_order_id = rows[-1]["id"]


async def retry_paid_orders_without_pdfs(db, dispatcher) -> None:
    while True:
        try:
            submitted = await submit_paid_orders_without_pdfs(db, dispatcher)
            if submitted:
                logger.info(
                    "Rattrapage : %s demande(s) de job envoyée(s)",
                    submitted,
                )
        except (asyncpg.PostgresError, asyncpg.InterfaceError):
            logger.exception("Rattrapage des commandes payées indisponible")

        await asyncio.sleep(RECOVERY_INTERVAL_SECONDS)
