import logging
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from redis.exceptions import RedisError

from jobs import GROUP, STREAM

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)


def pending_job_count(redis_client) -> int:
    if not redis_client.exists(STREAM):
        return 0

    for group in redis_client.xinfo_groups(STREAM):
        if group.get("name") == GROUP:
            lag = group.get("lag")
            if lag is None:
                raise RuntimeError("Redis did not provide the consumer group lag")
            return max(0, int(lag))

    return int(redis_client.xlen(STREAM))


def make_handler(redis_client):
    class MetricsHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path != "/metrics":
                self.send_error(404)
                return

            try:
                waiting = pending_job_count(redis_client)
            except RedisError:
                logger.exception("Could not read the Redis job queue")
                self.send_error(503, "Redis job queue metrics unavailable")
                return
            except RuntimeError:
                logger.exception("Could not determine the Redis job queue lag")
                self.send_error(503, "Redis job queue metrics unavailable")
                return

            body = (
                "# HELP concert_jobs_waiting Jobs waiting to be claimed by a worker.\n"
                "# TYPE concert_jobs_waiting gauge\n"
                f"concert_jobs_waiting {waiting}\n"
            ).encode("utf-8")
            self.send_response(200)
            self.send_header(
                "Content-Type", "text/plain; version=0.0.4; charset=utf-8"
            )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, _format, *_args):
            return

    return MetricsHandler


def main() -> None:
    from main import make_redis

    redis_client = make_redis(socket_timeout=5)
    port = int(os.getenv("METRICS_PORT", "9100"))
    server = ThreadingHTTPServer(
        ("0.0.0.0", port),
        make_handler(redis_client),
    )
    logger.info("Prometheus metrics listening on port %s", port)
    try:
        server.serve_forever()
    finally:
        server.server_close()
        redis_client.close()


if __name__ == "__main__":
    main()
