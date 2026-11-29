"""TCP : worker -> dispatcher.

Protocole : une requête = une connexion = une ligne JSON terminée par \\n.
La réponse est aussi une ligne JSON.

  {"op":"ping"}
  {"op":"pull","worker_id":"w1","wait_seconds":20}
      -> {"ok":true,"has_job":true,"job_id":"..","order_id":42,"attempt":1}
      -> {"ok":true,"has_job":false}
  {"op":"heartbeat","worker_id":"w1","job_id":".."}
  {"op":"complete","worker_id":"w1","job_id":"..","pdf_path":"tickets/order_42.pdf"}
  {"op":"fail","worker_id":"w1","job_id":"..","error_message":"..","retryable":true}

Erreur : {"ok":false,"error":"FAILED_PRECONDITION","detail":"..."}
"""
import json
import logging
import socketserver
import threading

from redis.exceptions import RedisError

from jobs import JobError, JobQueue

logger = logging.getLogger(__name__)

MAX_REQUEST_BYTES = 64 * 1024
REQUEST_TIMEOUT = 35   # > MAX_WAIT_SECONDS (20 s)


def _text(request: dict, field: str) -> str:
    value = request.get(field)
    if not isinstance(value, str) or not value:
        raise JobError("INVALID_ARGUMENT", f"{field} est obligatoire")
    return value


def handle(queue: JobQueue, request) -> dict:
    if not isinstance(request, dict):
        raise JobError("INVALID_ARGUMENT", "La requête doit être un objet JSON")

    op = request.get("op")
    if op == "ping":
        return {"status": "ready"}

    if op == "pull":
        wait = request.get("wait_seconds", 20)
        if type(wait) is not int:
            raise JobError("INVALID_ARGUMENT", "wait_seconds doit être un entier")
        job = queue.pull(_text(request, "worker_id"), wait)
        return {"has_job": False} if job is None else {"has_job": True, **job}

    if op == "heartbeat":
        queue.heartbeat(_text(request, "job_id"), _text(request, "worker_id"))
        return {}

    if op == "complete":
        queue.complete(
            _text(request, "job_id"), _text(request, "worker_id"), _text(request, "pdf_path")
        )
        return {}

    if op == "fail":
        error = request.get("error_message", "")
        retryable = request.get("retryable", False)
        if not isinstance(error, str) or type(retryable) is not bool:
            raise JobError("INVALID_ARGUMENT", "error_message ou retryable invalide")
        queue.fail(_text(request, "job_id"), _text(request, "worker_id"), error, retryable)
        return {}

    raise JobError("INVALID_ARGUMENT", "Opération inconnue")


class _Handler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        self.request.settimeout(REQUEST_TIMEOUT)
        try:
            line = self.rfile.readline(MAX_REQUEST_BYTES + 1)
        except OSError:
            return
        if not line:
            return

        try:
            if len(line) > MAX_REQUEST_BYTES or not line.endswith(b"\n"):
                raise JobError("INVALID_ARGUMENT", "Requête trop grande ou incomplète")
            try:
                request = json.loads(line)
            except (json.JSONDecodeError, UnicodeDecodeError):
                raise JobError("INVALID_ARGUMENT", "JSON invalide")
            reply = {"ok": True, **handle(self.server.queue, request)}
        except JobError as error:
            reply = {"ok": False, "error": error.code, "detail": error.detail}
        except RedisError:
            logger.exception("Redis indisponible")
            reply = {"ok": False, "error": "UNAVAILABLE", "detail": "Redis indisponible"}

        try:
            self.wfile.write(json.dumps(reply, separators=(",", ":")).encode() + b"\n")
        except OSError:
            pass   # le worker a raccroché


class _Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


class TcpWorkerServer:
    def __init__(self, queue: JobQueue, port: int = 9000):
        self._server = _Server(("0.0.0.0", port), _Handler)
        self._server.queue = queue
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="tcp-workers", daemon=True
        )

    def start(self) -> None:
        self._thread.start()
        logger.info("Serveur TCP workers sur le port %s", self._server.server_address[1])

    def stop(self) -> None:
        if self._thread.is_alive():
            self._server.shutdown()
            self._thread.join(timeout=5)
        self._server.server_close()
