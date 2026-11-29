import json
import socket

from jobs import JobQueue
from tcp_server import TcpWorkerServer

class PingQueue:
    pass


class PassiveQueueRedis:
    def register_script(self, script):
        return lambda **kwargs: "job-1"

    def xgroup_create(self, *args, **kwargs):
        return None


def send_tcp(port, request):
    with socket.create_connection(("127.0.0.1", port), timeout=2) as client:
        client.sendall(json.dumps(request).encode() + b"\n")
        stream = client.makefile("rb")
        return json.loads(stream.readline())


def test_tcp_server_real_socket_ping():
    server = TcpWorkerServer(PingQueue(), port=0)
    server.start()
    port = server._server.server_address[1]

    try:
        reply = send_tcp(port, {"op": "ping"})
        assert reply == {"ok": True, "status": "ready"}
    finally:
        server.stop()


def test_tcp_server_rejects_pull_when_dispatcher_is_passive():
    queue = JobQueue(PassiveQueueRedis())
    queue.deactivate()
    server = TcpWorkerServer(queue, port=0)
    server.start()
    port = server._server.server_address[1]

    try:
        reply = send_tcp(
            port,
            {"op": "pull", "worker_id": "worker-1", "wait_seconds": 1},
        )
        assert reply["ok"] is False
        assert reply["error"] == "UNAVAILABLE"
        assert "passif" in reply["detail"]
    finally:
        server.stop()
