from unittest.mock import Mock

import pytest

import dispatcher_pb2
from grpc_server import DispatcherServicer
from jobs import JobError, JobQueue


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.submit_script = lambda **_: "job-123"
        self.register_script = Mock(return_value=self.submit_script)

    def hget(self, key, field):
        if key == "job:job-123" and field == "status":
            return "pending"
        return None

    def get(self, key):
        return "job-123" if key == "order_job:42" else None

    def hgetall(self, key):
        if key == "job:job-123":
            return {
                "status": "pending",
                "order_id": "42",
                "attempt": "0",
            }
        return {}

    def xgroup_create(self, *args, **kwargs):
        return None


class FakeContext:
    def abort(self, status, detail):
        raise RuntimeError((status, detail))


def test_submit_returns_job_id_and_pending_status():
    queue = JobQueue(FakeRedis())

    job_id, status = queue.submit(42)

    assert job_id == "job-123"
    assert status == "pending"


def test_get_returns_job_data():
    queue = JobQueue(FakeRedis())

    job = queue.get("job-123")

    assert job["order_id"] == "42"
    assert job["status"] == "pending"


def test_get_for_order_returns_job_id_and_data():
    queue = JobQueue(FakeRedis())

    job_id, job = queue.get_for_order(42)

    assert job_id == "job-123"
    assert job["order_id"] == "42"
    assert job["status"] == "pending"


def test_get_for_order_without_job_raises_not_found():
    queue = JobQueue(FakeRedis())

    with pytest.raises(JobError) as exc:
        queue.get_for_order(99)

    assert exc.value.code == "NOT_FOUND"


def test_grpc_get_order_job_status_returns_job_state():
    service = DispatcherServicer(JobQueue(FakeRedis()))

    response = service.GetOrderJobStatus(
        dispatcher_pb2.GetOrderJobStatusRequest(order_id=42),
        FakeContext(),
    )

    assert response.job_id == "job-123"
    assert response.order_id == 42
    assert response.state == dispatcher_pb2.JOB_STATE_PENDING


def test_get_unknown_job_raises_not_found():
    queue = JobQueue(FakeRedis())

    with pytest.raises(JobError) as exc:
        queue.get("unknown")

    assert exc.value.code == "NOT_FOUND"


def test_passive_dispatcher_rejects_worker_pull():
    queue = JobQueue(FakeRedis())
    queue.deactivate()

    with pytest.raises(JobError) as exc:
        queue.pull("worker-1", 1)

    assert exc.value.code == "UNAVAILABLE"
    assert "passif" in exc.value.detail


def test_active_dispatcher_allows_pull():
    redis = FakeRedis()
    redis.xautoclaim = Mock(return_value=("0-0", [], []))
    redis.xreadgroup = Mock(return_value=None)
    queue = JobQueue(redis)
    queue.activate()

    assert queue.pull("worker-1", 0) is None
