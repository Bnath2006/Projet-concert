import asyncio
import logging

import asyncpg
import grpc

import dispatcher_pb2

logger = logging.getLogger(__name__)

RECOVERY_INTERVAL_SECONDS = 30
RECOVERY_BATCH_SIZE = 100


async def _restore_pdf_path(db, dispatcher, order_id: int, job_id: str) -> None:
    """Job terminé mais lien absent : écriture perdue lors d'une bascule PostgreSQL."""
    job = await dispatcher.GetJobStatus(
        dispatcher_pb2.GetJobStatusRequest(job_id=job_id),
        timeout=3,
    )
    if job.state != dispatcher_pb2.JOB_STATE_COMPLETED or not job.pdf_path:
        return
    await db.fetchrow(
        """
        UPDATE commandes SET pdf_path = $1
        WHERE id = $2 AND pdf_path IS NULL
        RETURNING id
        """,
        job.pdf_path,
        order_id,
    )
    logger.warning("Lien du PDF restauré pour la commande %s", order_id)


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
                response = await dispatcher.SubmitJob(
                    dispatcher_pb2.SubmitJobRequest(order_id=order_id),
                    timeout=3,
                )
                submitted += 1
                if response.state == dispatcher_pb2.JOB_STATE_COMPLETED:
                    await _restore_pdf_path(
                        db, dispatcher, order_id, response.job_id
                    )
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
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError):
            logger.exception("Rattrapage des commandes payées indisponible")

        await asyncio.sleep(RECOVERY_INTERVAL_SECONDS)
