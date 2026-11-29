import pytest

from jobs import JobError
from tcp_server import handle


class QueueStub:
    def __init__(self):
        self.calls = []

    def pull(self, worker_id, wait_seconds):
        self.calls.append(("pull", worker_id, wait_seconds))
        return None

    def heartbeat(self, job_id, worker_id):
        self.calls.append(("heartbeat", job_id, worker_id))

    def complete(self, job_id, worker_id, pdf_path):
        self.calls.append(("complete", job_id, worker_id, pdf_path))

    def fail(self, job_id, worker_id, error, retryable):
        self.calls.append(("fail", job_id, worker_id, error, retryable))


def test_tcp_ping():
    assert handle(QueueStub(), {"op": "ping"}) == {"status": "ready"}


@pytest.mark.parametrize(
    ("payload", "code"),
    [
        ([], "INVALID_ARGUMENT"),
        ({}, "INVALID_ARGUMENT"),
        ({"op": "pull", "worker_id": "", "wait_seconds": 20}, "INVALID_ARGUMENT"),
        ({"op": "pull", "worker_id": "w1", "wait_seconds": "20"}, "INVALID_ARGUMENT"),
    ],
)
def test_tcp_rejects_invalid_requests(payload, code):
    with pytest.raises(JobError) as exc:
        handle(QueueStub(), payload)

    assert exc.value.code == code


def test_tcp_complete_forwards_fields():
    queue = QueueStub()

    reply = handle(
        queue,
        {
            "op": "complete",
            "worker_id": "w1",
            "job_id": "job-1",
            "pdf_path": "tickets/order_42.pdf",
        },
    )

    assert reply == {}
    assert queue.calls == [
        ("complete", "job-1", "w1", "tickets/order_42.pdf")
    ]
