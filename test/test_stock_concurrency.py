"""Concurrence réelle sur le stock (PostgreSQL requis, opt-in)."""
import asyncio
import os
import uuid

import asyncpg
import pytest
from fastapi import HTTPException

from expiration import expire_unpaid_orders
from routes.orders import OrderItem, _create_order_once

STOCK = 5
BUYERS = 20


@pytest.mark.skipif(
    os.getenv("RUN_POSTGRES_INTEGRATION") != "1",
    reason="définir RUN_POSTGRES_INTEGRATION=1 et PGHOST/PGPORT/PGDATABASE/PGUSER/PGPASSWORD",
)
def test_no_oversell_and_unpaid_orders_release_stock():
    async def scenario():
        async with asyncpg.create_pool(
            host=os.getenv("PGHOST", "127.0.0.1"),
            port=int(os.getenv("PGPORT", "5432")),
            database=os.getenv("PGDATABASE", "concert"),
            user=os.getenv("PGUSER", "concert"),
            password=os.environ["PGPASSWORD"],
            min_size=1,
            max_size=10,
        ) as pool:
            user_id = await pool.fetchval(
                "INSERT INTO users (name, email, password_hash) VALUES ('test', $1, 'x') RETURNING id",
                f"stock-{uuid.uuid4().hex}@example.com",
            )
            event_id = await pool.fetchval(
                "INSERT INTO events (name, event_date, status) "
                "VALUES ('test stock', now(), 'published') RETURNING id"
            )
            ticket_id = await pool.fetchval(
                "INSERT INTO tickets (event_id, name, price, quantity_total) "
                "VALUES ($1, 'test', 10, $2) RETURNING id",
                event_id,
                STOCK,
            )

            async def buy():
                try:
                    await _create_order_once(
                        pool,
                        user_id,
                        [OrderItem(ticket_id=ticket_id, quantity=1)],
                        [ticket_id],
                        uuid.uuid4(),
                    )
                    return 201
                except HTTPException as error:
                    return error.status_code

            try:
                results = await asyncio.gather(*(buy() for _ in range(BUYERS)))
                sold = await pool.fetchval(
                    "SELECT quantity_sold FROM tickets WHERE id = $1", ticket_id
                )
                # Une commande payée et une récente gardent leur stock ; trois expirent.
                ids = [
                    row["id"]
                    for row in await pool.fetch(
                        "SELECT id FROM commandes WHERE user_id = $1 ORDER BY id", user_id
                    )
                ]
                await pool.execute(
                    "UPDATE commandes SET created_at = now() - interval '1 year' "
                    "WHERE id = ANY($1::bigint[])",
                    ids[1:],
                )
                await pool.execute(
                    "UPDATE commandes SET status = 'paid' WHERE id = $1", ids[1]
                )
                # 300 jours : ne touche pas aux vraies commandes de la base. Deux
                # passages simultanés, comme avec deux instances de l'API.
                expired = await asyncio.gather(
                    *(expire_unpaid_orders(pool, 300 * 24 * 60) for _ in range(2))
                )
                remaining = await pool.fetchval(
                    "SELECT quantity_sold FROM tickets WHERE id = $1", ticket_id
                )
                return results, sold, sum(expired), remaining
            finally:
                await pool.execute(
                    "DELETE FROM lignes_commande WHERE ticket_id = $1", ticket_id
                )
                await pool.execute("DELETE FROM commandes WHERE user_id = $1", user_id)
                await pool.execute("DELETE FROM tickets WHERE id = $1", ticket_id)
                await pool.execute("DELETE FROM events WHERE id = $1", event_id)
                await pool.execute("DELETE FROM users WHERE id = $1", user_id)

    results, sold, expired, remaining = asyncio.run(scenario())

    assert results.count(201) == STOCK
    assert results.count(409) == BUYERS - STOCK
    assert sold == STOCK
    assert expired == 3
    assert remaining == 2
