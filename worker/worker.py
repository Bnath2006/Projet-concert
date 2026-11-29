import logging
import os
import socket
import threading
import time
import uuid

from db import PermanentError, load_order, save_pdf_path
from pdf_generator import generate_pdf
from storage import ensure_bucket, store_pdf
from tcp_client import RemoteError, call

logger = logging.getLogger("worker")

WORKER_ID = f"{socket.gethostname()}-{uuid.uuid4().hex[:8]}"
HEARTBEAT_INTERVAL = 10                          # < 30 s (délai de reprise du dispatcher)
PULL_WAIT = int(os.getenv("PULL_WAIT", "10"))    # durée du long polling
shutdown = threading.Event()


def with_retry(action, tries: int = 10, delay: float = 2):
    """Réessaie pendant une bascule du dispatcher (~13 s maximum)."""
    for attempt in range(1, tries + 1):
        try:
            return action()
        except RemoteError as error:
            if error.code != "UNAVAILABLE" or attempt == tries:
                raise
        except OSError:
            if attempt == tries:
                raise
        time.sleep(delay)


def heartbeat_loop(job_id: str, stop: threading.Event, lost: threading.Event) -> None:
    while not stop.wait(HEARTBEAT_INTERVAL):
        try:
            with_retry(
                lambda: call("heartbeat", worker_id=WORKER_ID, job_id=job_id),
                tries=2,
            )
        except RemoteError as error:
            if error.code in ("FAILED_PRECONDITION", "NOT_FOUND"):
                logger.warning("Job %s réattribué à un autre worker", job_id)
                lost.set()
                return
            logger.warning("Heartbeat refusé : %s", error)
        except OSError as error:
            logger.warning("Heartbeat impossible : %s", error)


def report_failure(job_id: str, error: Exception, retryable: bool) -> None:
    try:
        with_retry(lambda: call(
            "fail", worker_id=WORKER_ID, job_id=job_id,
            error_message=str(error)[:500], retryable=retryable,
        ))
    except (OSError, RemoteError):
        logger.error("Échec non signalé : le dispatcher reprendra le job après le délai")


def process(job: dict) -> None:
    job_id, order_id = job["job_id"], job["order_id"]
    logger.info("Job %s : commande %s (tentative %s)", job_id, order_id, job.get("attempt"))

    stop, lost = threading.Event(), threading.Event()
    heartbeat = threading.Thread(target=heartbeat_loop, args=(job_id, stop, lost), daemon=True)
    heartbeat.start()

    try:
        order = load_order(order_id)
        pdf_bytes = generate_pdf(order)
        if lost.is_set():
            return   # un autre worker a le job : on ne publie rien

        # Ordre important : fichier d'abord, lien ensuite, fin du job en dernier.
        # Un crash entre deux étapes ne laisse jamais un lien vers un fichier absent.
        pdf_path = store_pdf(order_id, pdf_bytes)
        save_pdf_path(order_id, pdf_path)
        with_retry(lambda: call(
            "complete", worker_id=WORKER_ID, job_id=job_id, pdf_path=pdf_path
        ))
        logger.info("Job %s terminé : %s", job_id, pdf_path)

    except PermanentError as error:
        logger.error("Job %s abandonné : %s", job_id, error)
        report_failure(job_id, error, retryable=False)
    except RemoteError as error:
        if error.code in ("FAILED_PRECONDITION", "NOT_FOUND"):
            logger.warning("Job %s réattribué, résultat ignoré", job_id)
        else:
            logger.exception("Job %s : dispatcher en erreur", job_id)
    except Exception as error:   # base, stockage, PDF...
        logger.exception("Job %s en erreur", job_id)
        report_failure(job_id, error, retryable=True)
    finally:
        stop.set()
        heartbeat.join(timeout=2)


def wait_for_storage() -> None:
    """Crée le bucket au démarrage ; attend que RustFS soit prêt."""
    while not shutdown.is_set():
        try:
            ensure_bucket()
            return
        except Exception as error:
            logger.warning("Stockage indisponible (%s), nouvel essai dans 3 s", error)
            shutdown.wait(3)


def main() -> None:
    logger.info("Worker %s démarré", WORKER_ID)
    wait_for_storage()

    while not shutdown.is_set():
        try:
            response = call(
                "pull", timeout=PULL_WAIT + 10,
                worker_id=WORKER_ID, wait_seconds=PULL_WAIT,
            )
        except (OSError, RemoteError) as error:
            logger.warning("pull impossible (%s), nouvel essai", error)
            shutdown.wait(2)
            continue

        if response.get("has_job"):
            process(response)   # un arrêt demandé attend la fin du job en cours

    logger.info("Worker arrêté")