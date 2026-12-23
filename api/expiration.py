"""Libère le stock réservé par les commandes jamais payées."""
import asyncio
import logging
import os

import asyncpg

from database import retry_database_operation

logger = logging.getLogger(__name__)

EXPIRATION_INTERVAL_SECONDS = 60
EXPIRATION_BATCH_SIZE = 100


def expiration_minutes() -> int:
    minutes = int(os.getenv("ORDER_EXPIRATION_MINUTES", "15"))
    if minutes < 1:
        raise RuntimeError("ORDER_EXPIRATION_MINUTES doit valoir au moins 1")
    return minutes


async def expire_unpaid_orders(db, minutes: int) -> int:
    """Expire un lot de commandes. Rejouable : seules les commandes `pending` sont prises."""

    async def expire_once():
        async with db.acquire() as conn:
            async with conn.transaction():
                # SKIP LOCKED : ignore une commande en cours de paiement, ou déjà
                # prise par l'autre instance de l'API.
                rows = await conn.fetch(
                    """
                    SELECT id FROM commandes
                    WHERE status = 'pending'
                      AND created_at < NOW() - make_interval(mins => $1)
                    ORDER BY id
                    LIMIT $2
                    FOR UPDATE SKIP LOCKED
                    """,
                    minutes,
                    EXPIRATION_BATCH_SIZE,
                )
                order_ids = [row["id"] for row in rows]
                if not order_ids:
                    return 0

                # Même ordre de verrouillage que la création de commande : pas d'interblocage.
                await conn.fetch(
                    """
                    SELECT id FROM tickets
                    WHERE id IN (
                        SELECT ticket_id FROM lignes_commande
                        WHERE commande_id = ANY($1::bigint[])
                    )
                    ORDER BY id
                    FOR UPDATE
                    """,
                    order_ids,
                )
                await conn.execute(
                    """
                    UPDATE tickets t
                    SET quantity_sold = t.quantity_sold - l.quantity
                    FROM (
                        SELECT ticket_id, SUM(quantity)::integer AS quantity
                        FROM lignes_commande
                        WHERE commande_id = ANY($1::bigint[])
                        GROUP BY ticket_id
                    ) l
                    WHERE t.id = l.ticket_id
                    """,
                    order_ids,
                )
                await conn.execute(
                    "UPDATE commandes SET status = 'expired' WHERE id = ANY($1::bigint[])",
                    order_ids,
                )
                return len(order_ids)

    return await retry_database_operation(expire_once)


async def expire_unpaid_orders_forever(db, cache, minutes: int) -> None:
    while True:
        try:
            expired = await expire_unpaid_orders(db, minutes)
            if expired:
                await cache.invalidate_prefix("tickets:")
                logger.info("%s commande(s) impayée(s) expirée(s)", expired)
            if expired == EXPIRATION_BATCH_SIZE:
                continue   # il en reste peut-être : lot suivant sans attendre
        except (asyncpg.PostgresError, asyncpg.InterfaceError, OSError):
            logger.exception("Expiration des commandes indisponible")

        await asyncio.sleep(EXPIRATION_INTERVAL_SECONDS)
