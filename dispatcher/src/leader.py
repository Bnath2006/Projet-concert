"""Élection actif/passif par verrou Redis.

Le verrou expire tout seul (TTL). L'actif le renouvelle toutes les 3 s ;
s'il meurt, le passif le prend au bout de 10 s au plus.
"""
import logging
import threading
import time
import uuid

from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

LEADER_KEY = "dispatcher:leader"
TTL_MS = 10_000
RENEW_INTERVAL = 3

# Atomiques : on ne touche au verrou que si on en est encore le propriétaire
RENEW_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('pexpire', KEYS[1], ARGV[2])
end
return 0
"""
RELEASE_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
end
return 0
"""


class LeaderElection:
    def __init__(self, redis_client, on_elected, on_demoted):
        self.redis = redis_client
        self.on_elected = on_elected
        self.on_demoted = on_demoted
        self.instance_id = uuid.uuid4().hex
        self.is_leader = False
        self._last_renew = 0.0
        self._stop = threading.Event()

    def run(self) -> None:
        while not self._stop.is_set():
            try:
                if self.is_leader:
                    self._renew()
                else:
                    self._try_acquire()
            except RedisError:
                logger.exception("Redis injoignable pendant l'élection")
                # Impossible de renouveler : on abdique avant l'expiration du verrou
                if self.is_leader and time.monotonic() - self._last_renew > TTL_MS / 1000 * 0.7:
                    self._demote()
            self._stop.wait(RENEW_INTERVAL)

        if self.is_leader:
            self._release()   # arrêt propre : bascule immédiate

    def stop(self) -> None:
        self._stop.set()

    def _try_acquire(self) -> None:
        if not self.redis.set(LEADER_KEY, self.instance_id, nx=True, px=TTL_MS):
            return
        self._last_renew = time.monotonic()
        self.is_leader = True
        logger.info("Ce dispatcher devient ACTIF")
        try:
            self.on_elected()
        except Exception:
            logger.exception("Démarrage impossible, le verrou est rendu")
            self._release()

    def _renew(self) -> None:
        if self.redis.eval(RENEW_SCRIPT, 1, LEADER_KEY, self.instance_id, TTL_MS):
            self._last_renew = time.monotonic()
        else:
            logger.warning("Verrou perdu : passage en PASSIF")
            self._demote()

    def _demote(self) -> None:
        self.is_leader = False
        self.on_demoted()

    def _release(self) -> None:
        try:
            self.redis.eval(RELEASE_SCRIPT, 1, LEADER_KEY, self.instance_id)
        except RedisError:
            pass
        self._demote()