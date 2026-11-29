import pytest

from jobs import GROUP, STREAM
from metrics_exporter import pending_job_count


class FakeRedis:
    def __init__(self, exists=True, groups=None, stream_length=0):
        self.stream_exists = exists
        self.groups = groups or []
        self.stream_length = stream_length

    def exists(self, key):
        assert key == STREAM
        return self.stream_exists

    def xinfo_groups(self, key):
        assert key == STREAM
        return self.groups

    def xlen(self, key):
        assert key == STREAM
        return self.stream_length


def test_empty_stream_has_no_waiting_jobs():
    assert pending_job_count(FakeRedis(exists=False)) == 0


def test_pending_count_uses_worker_group_lag():
    redis_client = FakeRedis(
        groups=[
            {"name": "other", "lag": 9},
            {"name": GROUP, "lag": 3},
        ]
    )

    assert pending_job_count(redis_client) == 3


def test_missing_consumer_group_counts_undelivered_stream_entries():
    assert pending_job_count(FakeRedis(groups=[], stream_length=2)) == 2


def test_unknown_consumer_group_lag_is_not_reported_as_zero():
    redis_client = FakeRedis(groups=[{"name": GROUP, "lag": None}])

    with pytest.raises(RuntimeError, match="consumer group lag"):
        pending_job_count(redis_client)
