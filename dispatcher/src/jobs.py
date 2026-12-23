"""Toute la logique des jobs (Redis). Utilisée par le serveur gRPC et le serveur TCP."""
import threading
import time
import uuid

from redis.exceptions import ResponseError

STREAM = "ticket_jobs"
GROUP = "workers"
MAX_ATTEMPTS = 3          # nombre maximum de tentatives par job
MAX_WAIT_SECONDS = 20     # durée max d'un pull (long polling)
FINISHED_JOB_TTL = 7 * 24 * 3600       # un job terminé est gardé 7 jours
IDLE_CONSUMER_MS = 24 * 3600 * 1000    # worker disparu depuis 24 h
CLAIM_IDLE_MS = 30_000    # sans heartbeat pendant 30 s => worker considéré mort

SUBMIT_LUA = """
local existing = redis.call('GET', KEYS[1])
if existing then return existing end
redis.call('SET', KEYS[1], ARGV[1])
redis.call('HSET', KEYS[2],
    'order_id', ARGV[2], 'status', 'pending', 'attempt', 0,
    'worker_id', '', 'error_message', '', 'pdf_path', '',
    'created_at', ARGV[3], 'updated_at', ARGV[3])
redis.call('XADD', KEYS[3], '*', 'job_id', ARGV[1], 'order_id', ARGV[2])
return ARGV[1]
"""


class JobError(Exception):
    """code : INVALID_ARGUMENT, NOT_FOUND, FAILED_PRECONDITION ou UNAVAILABLE."""

    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code
        self.detail = detail


def now() -> int:
    return int(time.time())


class JobQueue:
    def __init__(self, redis_client):
        self.redis = redis_client
        self._submit = redis_client.register_script(SUBMIT_LUA)
        self._active = threading.Event()
        self._active.set()

    # --- actif / passif : coupe les pull en cours quand le nœud devient passif
    def activate(self) -> None:
        self._active.set()

    def deactivate(self) -> None:
        self._active.clear()

    def _check_active(self) -> None:
        if not self._active.is_set():
            raise JobError("UNAVAILABLE", "Ce dispatcher est passif")

    # --- côté API ---------------------------------------------------------
    def submit(self, order_id: int) -> tuple[str, str]:
        new_id = uuid.uuid4().hex
        job_id = self._submit(
            keys=[f"order_job:{order_id}", f"job:{new_id}", STREAM],
            args=[new_id, order_id, now()],
        )
        status = self.redis.hget(f"job:{job_id}", "status") or "pending"
        return job_id, status

    def get(self, job_id: str) -> dict:
        job = self.redis.hgetall(f"job:{job_id}")
        if not job:
            raise JobError("NOT_FOUND", "Job introuvable")
        return job

    def get_for_order(self, order_id: int) -> tuple[str, dict]:
        job_id = self.redis.get(f"order_job:{order_id}")
        if not job_id:
            raise JobError("NOT_FOUND", "Aucun job pour cette commande")
        return job_id, self.get(job_id)

    # --- côté worker ------------------------------------------------------
    def pull(self, worker_id: str, wait_seconds: int) -> dict | None:
        """Long polling : bloque jusqu'à un job ou la fin de wait_seconds."""
        wait_seconds = min(max(wait_seconds, 0), MAX_WAIT_SECONDS)
        self._ensure_group()
        deadline = time.monotonic() + wait_seconds

        while True:
            self._check_active()
            entry = self._claim_orphan(worker_id) or self._read_new(worker_id, deadline)
            if entry is not None:
                job = self._start(entry, worker_id)
                if job is not None:
                    return job
                continue
            if time.monotonic() >= deadline:
                return None

    def heartbeat(self, job_id: str, worker_id: str) -> None:
        job = self._owned(job_id, worker_id)
        # Remet à zéro le temps d'inactivité du message (évite qu'il soit repris)
        claimed = self.redis.xclaim(
            STREAM, GROUP, worker_id, min_idle_time=0, message_ids=[job["stream_id"]]
        )
        if not claimed:
            raise JobError("FAILED_PRECONDITION", "Le job n'est plus assigné à ce worker")

    def complete(self, job_id: str, worker_id: str, pdf_path: str) -> None:
        job = self.redis.hgetall(f"job:{job_id}")
        if job.get("status") == "completed" and job.get("worker_id") == worker_id:
            return  # déjà terminé : un retry du worker est sans danger
        job = self._owned(job_id, worker_id)
        with self.redis.pipeline(transaction=True) as pipe:
            pipe.hset(f"job:{job_id}", mapping={
                "status": "completed", "pdf_path": pdf_path, "updated_at": now(),
            })
            pipe.xack(STREAM, GROUP, job["stream_id"])
            pipe.execute()

    def fail(self, job_id: str, worker_id: str, error: str, retryable: bool) -> None:
        job = self._owned(job_id, worker_id)
        with self.redis.pipeline(transaction=True) as pipe:
            if retryable and int(job["attempt"]) < MAX_ATTEMPTS:
                # On remet le job en file : nouveau message, ancien acquitté
                pipe.xadd(STREAM, {"job_id": job_id, "order_id": job["order_id"]})
                pipe.hset(f"job:{job_id}", mapping={
                    "status": "pending", "worker_id": "",
                    "error_message": error, "updated_at": now(),
                })
            else:
                pipe.hset(f"job:{job_id}", mapping={
                    "status": "failed", "error_message": error, "updated_at": now(),
                })
            pipe.xack(STREAM, GROUP, job["stream_id"])
            pipe.execute()

    # --- purge ------------------------------------------------------------
    def purge(self) -> None:
        """Supprime ce qui ne sert plus. Ne touche jamais un job en attente ou en cours."""
        self._purge_stream()
        for key in self.redis.scan_iter(match="job:*", count=100):
            if self.redis.ttl(key) != -1:
                continue   # expiration déjà programmée
            status, order_id = self.redis.hmget(key, "status", "order_id")
            if status not in ("completed", "failed"):
                continue
            order_key = f"order_job:{order_id}"
            with self.redis.pipeline(transaction=True) as pipe:
                if self.redis.get(order_key) == key.removeprefix("job:"):
                    pipe.expire(order_key, FINISHED_JOB_TTL)
                pipe.expire(key, FINISHED_JOB_TTL)
                pipe.execute()

    def _purge_stream(self) -> None:
        self._ensure_group()
        group = next(
            g for g in self.redis.xinfo_groups(STREAM) if g["name"] == GROUP
        )
        # Tout ce qui précède le plus ancien message non acquitté est terminé.
        # XTRIM plutôt que XDEL : XDEL rendrait incalculable le lag lu par Prometheus.
        oldest = self.redis.xpending(STREAM, GROUP)["min"] or group["last-delivered-id"]
        self.redis.xtrim(STREAM, minid=oldest, approximate=False)

        for consumer in self.redis.xinfo_consumers(STREAM, GROUP):
            if consumer["pending"] == 0 and consumer["idle"] > IDLE_CONSUMER_MS:
                self.redis.xgroup_delconsumer(STREAM, GROUP, consumer["name"])

    # --- interne ----------------------------------------------------------
    def _ensure_group(self) -> None:
        try:
            # id="0" : les jobs soumis avant la création du groupe ne sont pas perdus
            self.redis.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
        except ResponseError as error:
            if "BUSYGROUP" not in str(error):
                raise

    def _claim_orphan(self, worker_id: str):
        """Reprend un job dont le worker ne donne plus de nouvelles."""
        cursor = "0-0"
        while True:
            cursor, entries, _deleted = self.redis.xautoclaim(
                STREAM, GROUP, worker_id,
                min_idle_time=CLAIM_IDLE_MS, start_id=cursor, count=1,
            )
            if entries:
                return entries[0]
            if cursor in ("0-0", "0"):
                return None

    def _read_new(self, worker_id: str, deadline: float):
        remaining = deadline - time.monotonic()
        # Blocs de 1 s maximum : on revérifie régulièrement que le nœud est actif
        block = None if remaining <= 0 else min(1000, int(remaining * 1000) + 1)
        result = self.redis.xreadgroup(
            GROUP, worker_id, {STREAM: ">"}, count=1, block=block
        )
        return result[0][1][0] if result else None

    def _start(self, entry, worker_id: str) -> dict | None:
        stream_id, fields = entry
        job_id = fields["job_id"]
        key = f"job:{job_id}"

        status = self.redis.hget(key, "status")
        if status in ("completed", "failed"):
            self.redis.xack(STREAM, GROUP, stream_id)   # déjà terminé : on nettoie
            return None

        attempt = self.redis.hincrby(key, "attempt", 1)
        if attempt > MAX_ATTEMPTS:
            # Job qui fait planter les workers : on arrête de le redonner
            with self.redis.pipeline(transaction=True) as pipe:
                pipe.hset(key, mapping={
                    "status": "failed", "updated_at": now(),
                    "error_message": "Trop de tentatives (worker injoignable)",
                })
                pipe.xack(STREAM, GROUP, stream_id)
                pipe.execute()
            return None

        self.redis.hset(key, mapping={
            "status": "processing", "worker_id": worker_id,
            "stream_id": stream_id, "updated_at": now(),
        })
        return {
            "job_id": job_id,
            "order_id": int(fields["order_id"]),
            "attempt": attempt,
        }

    def _owned(self, job_id: str, worker_id: str) -> dict:
        job = self.redis.hgetall(f"job:{job_id}")
        if not job:
            raise JobError("NOT_FOUND", "Job introuvable")
        if job.get("status") != "processing" or job.get("worker_id") != worker_id:
            raise JobError("FAILED_PRECONDITION", "Ce job n'est plus assigné à ce worker")
        return job