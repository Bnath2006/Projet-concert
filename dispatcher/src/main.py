import logging
import os
import signal
import threading

import redis
from redis.exceptions import RedisError
from redis.sentinel import Sentinel

from grpc_server import create_grpc_server
from jobs import JobQueue
from leader import LeaderElection
from tcp_server import TcpWorkerServer

PURGE_INTERVAL = 600   # secondes

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")


def make_redis(socket_timeout: float) -> redis.Redis:
    sentinel_addresses = []
    for address in os.getenv(
        "REDIS_SENTINELS",
        "redis-sentinel-1:26379,redis-sentinel-2:26379,redis-sentinel-3:26379",
    ).split(","):
        host, separator, port = address.strip().rpartition(":")
        if not separator or not host:
            raise ValueError(f"Adresse Sentinel invalide : {address}")
        sentinel_addresses.append((host, int(port)))

    sentinel = Sentinel(
        sentinel_addresses,
        sentinel_kwargs={
            "socket_timeout": socket_timeout,
            "socket_connect_timeout": 2,
            "decode_responses": True,
        },
        password=os.getenv("REDIS_PASSWORD"),
        decode_responses=True,
        socket_timeout=socket_timeout,
        socket_connect_timeout=2,
    )
    return sentinel.master_for(
        os.getenv("REDIS_MASTER_NAME", "concert-master")
    )


class DispatcherNode:
    """Les deux serveurs ne tournent que sur le nœud actif."""

    def __init__(self):
        # timeout 5 s > blocs de 1 s du pull : une panne Redis ne bloque pas les threads
        self.queue = JobQueue(make_redis(socket_timeout=5))
        self.grpc_server = None
        self.tcp_server = None
        self._stop_purge = None

    def on_elected(self) -> None:
        self.queue.activate()
        self.grpc_server = create_grpc_server(self.queue, int(os.getenv("DISPATCHER_GRPC_PORT", "50051")))
        self.grpc_server.start()
        self.tcp_server = TcpWorkerServer(self.queue, int(os.getenv("DISPATCHER_TCP_PORT", "9000")))
        self.tcp_server.start()
        self._stop_purge = threading.Event()
        threading.Thread(
            target=self._purge_loop, args=(self._stop_purge,), name="purge", daemon=True
        ).start()

    def _purge_loop(self, stop: threading.Event) -> None:
        while True:
            try:
                self.queue.purge()
            except RedisError:
                logger.exception("Purge des anciens jobs impossible")
            if stop.wait(PURGE_INTERVAL):
                return

    def on_demoted(self) -> None:
        self.queue.deactivate()
        if self._stop_purge is not None:
            self._stop_purge.set()
            self._stop_purge = None
        if self.tcp_server is not None:
            self.tcp_server.stop()
            self.tcp_server = None
        if self.grpc_server is not None:
            self.grpc_server.stop(grace=2).wait()
            self.grpc_server = None


def main() -> None:
    node = DispatcherNode()
    # Client d'élection : timeout court pour détecter vite une panne Redis
    election = LeaderElection(make_redis(socket_timeout=2), node.on_elected, node.on_demoted)

    signal.signal(signal.SIGTERM, lambda *_: election.stop())
    signal.signal(signal.SIGINT, lambda *_: election.stop())

    election.run()   # bloque jusqu'à l'arrêt


if __name__ == "__main__":
    main()