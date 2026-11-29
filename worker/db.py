"""Accès PostgreSQL

Pendant une bascule du primaire, les connexions échouent quelques secondes :
chaque opération est donc réessayée si la connexion tombe.
"""
import logging
import os
import time

import psycopg2
from psycopg2.extras import RealDictCursor

logger = logging.getLogger(__name__)

class PermanentError(Exception):
    """Inutile de réessayer le job : il échouera toujours."""


class OrderNotFound(PermanentError):
    pass


class OrderNotPaid(PermanentError):
    pass


def _run(action, tries: int = 20, delay: float = 0.5):
    if tries < 1:
        raise ValueError("tries must be at least one")

    for attempt in range(1, tries + 1):
        try:
            if "DATABASE_URL" in os.environ:
                conn = psycopg2.connect(
                    os.environ["DATABASE_URL"],
                    connect_timeout=2,
                )
            else:
                conn = psycopg2.connect(
                    host=os.environ["PGHOST"],
                    port=os.getenv("PGPORT", "5432"),
                    dbname=os.environ["PGDATABASE"],
                    user=os.environ["PGUSER"],
                    password=os.environ["PGPASSWORD"],
                    connect_timeout=2,
                )
            try:
                return action(conn)
            finally:
                conn.close()
        except (psycopg2.OperationalError, psycopg2.InterfaceError) as error:
            sqlstate = getattr(error, "pgcode", None)
            retryable = (
                isinstance(error, psycopg2.InterfaceError)
                or sqlstate is None
                or sqlstate.startswith("08")
                or sqlstate in {"57P01", "57P02", "57P03"}
            )
            if not retryable or attempt == tries:
                raise
            wait = min(delay * (2 ** (attempt - 1)), 2)
            logger.warning(
                "PostgreSQL indisponible (%s), nouvel essai %s/%s dans %.1f s",
                error,
                attempt + 1,
                tries,
                wait,
            )
            time.sleep(wait)


def load_order(order_id: int) -> dict:
    def action(conn):
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                """
                SELECT c.status, l.id AS line_id, l.quantity, l.unit_price,
                       t.name AS ticket_name,
                       e.name AS event_name, e.location, e.event_date
                FROM commandes c
                JOIN lignes_commande l ON l.commande_id = c.id
                JOIN tickets t ON t.id = l.ticket_id
                JOIN events e ON e.id = t.event_id
                WHERE c.id = %s
                ORDER BY l.id
                """,
                (order_id,),
            )
            return cur.fetchall()

    rows = _run(action)
    if not rows:
        raise OrderNotFound(f"Commande {order_id} introuvable")
    if rows[0]["status"] != "paid":
        raise OrderNotPaid(f"Commande {order_id} non payée (statut {rows[0]['status']})")
    return {"id": order_id, "lines": rows}


def save_pdf_path(order_id: int, pdf_path: str) -> None:
    """Enregistre le lien du PDF. Rejouable sans danger (même valeur)."""
    def action(conn):
        with conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE commandes SET pdf_path = %s WHERE id = %s", (pdf_path, order_id))
                return cur.rowcount

    if _run(action) == 0:
        raise OrderNotFound(f"Commande {order_id} introuvable")
