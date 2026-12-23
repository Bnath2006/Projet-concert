"""Cycle de vie d'un job côté worker : reprise, échec, heartbeat, fin."""
import pytest

from jobs import GROUP, MAX_ATTEMPTS, STREAM, JobError, JobQueue


class FakePipeline:
    def __init__(self, redis):
        self.redis = redis

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def __getattr__(self, name):
        return getattr(self.redis, name)

    def execute(self):
        return None


class FakeRedis:
    def __init__(self, job=None, orphan=None):
        self.jobs = {"job:j1": dict(job)} if job else {}
        self.orphan = orphan
        self.added, self.acked, self.claims = [], [], []
        self.claim_result = ["1-0"]

    def register_script(self, _script):
        return None

    def pipeline(self, transaction):
        assert transaction is True
        return FakePipeline(self)

    def hgetall(self, key):
        return dict(self.jobs.get(key, {}))

    def hget(self, key, field):
        return self.jobs.get(key, {}).get(field)

    def hset(self, key, mapping):
        self.jobs.setdefault(key, {}).update(mapping)

    def hincrby(self, key, field, amount):
        value = int(self.jobs[key].get(field, 0)) + amount
        self.jobs[key][field] = str(value)
        return value

    def xadd(self, stream, fields):
        self.added.append((stream, fields))

    def xack(self, stream, group, message_id):
        self.acked.append((stream, group, message_id))

    def xclaim(self, *args, **kwargs):
        self.claims.append((args, kwargs))
        return self.claim_result

    def xgroup_create(self, *_args, **_kwargs):
        return None

    def xautoclaim(self, *_args, **_kwargs):
        entries, self.orphan = ([self.orphan] if self.orphan else []), None
        return "0-0", entries, []

    def xreadgroup(self, *_args, **_kwargs):
        return None


def processing_job(attempt=1, worker="w1"):
    return {
        "order_id": "42",
        "status": "processing",
        "worker_id": worker,
        "attempt": str(attempt),
        "stream_id": "1-0",
    }


ORPHAN = ("1-0", {"job_id": "j1", "order_id": "42"})
ACK = (STREAM, GROUP, "1-0")


def test_job_of_a_dead_worker_is_given_to_another_worker():
    redis = FakeRedis(processing_job(attempt=1, worker="mort"), orphan=ORPHAN)

    job = JobQueue(redis).pull("w2", 0)

    assert job == {"job_id": "j1", "order_id": 42, "attempt": 2}
    assert redis.jobs["job:j1"]["worker_id"] == "w2"


def test_job_that_keeps_killing_workers_ends_as_failed():
    redis = FakeRedis(processing_job(attempt=MAX_ATTEMPTS, worker="mort"), orphan=ORPHAN)

    assert JobQueue(redis).pull("w2", 0) is None
    assert redis.jobs["job:j1"]["status"] == "failed"
    assert redis.acked == [ACK]


def test_retryable_failure_requeues_the_job():
    redis = FakeRedis(processing_job(attempt=1))

    JobQueue(redis).fail("j1", "w1", "RustFS absent", retryable=True)

    assert redis.added == [(STREAM, {"job_id": "j1", "order_id": "42"})]
    assert redis.jobs["job:j1"]["status"] == "pending"
    assert redis.acked == [ACK]


@pytest.mark.parametrize(
    ("attempt", "retryable"), [(MAX_ATTEMPTS, True), (1, False)]
)
def test_final_failure_is_not_requeued(attempt, retryable):
    redis = FakeRedis(processing_job(attempt=attempt))

    JobQueue(redis).fail("j1", "w1", "erreur", retryable=retryable)

    assert redis.added == []
    assert redis.jobs["job:j1"]["status"] == "failed"
    assert redis.jobs["job:j1"]["error_message"] == "erreur"


def test_heartbeat_resets_idle_time_for_the_owner():
    redis = FakeRedis(processing_job())

    JobQueue(redis).heartbeat("j1", "w1")

    args, kwargs = redis.claims[0]
    assert args == (STREAM, GROUP, "w1")
    assert kwargs == {"min_idle_time": 0, "message_ids": ["1-0"]}


@pytest.mark.parametrize("operation", ["heartbeat", "complete", "fail"])
def test_former_owner_can_no_longer_act_on_the_job(operation):
    redis = FakeRedis(processing_job(worker="w2"))
    queue = JobQueue(redis)
    extra = {
        "heartbeat": (),
        "complete": ("tickets/order_42.pdf",),
        "fail": ("erreur", True),
    }[operation]

    with pytest.raises(JobError) as exc:
        getattr(queue, operation)("j1", "w1", *extra)

    assert exc.value.code == "FAILED_PRECONDITION"
    assert redis.jobs["job:j1"]["status"] == "processing"


def test_complete_can_be_replayed_safely():
    redis = FakeRedis(processing_job())
    queue = JobQueue(redis)

    queue.complete("j1", "w1", "tickets/order_42.pdf")
    queue.complete("j1", "w1", "tickets/order_42.pdf")

    assert redis.jobs["job:j1"]["status"] == "completed"
    assert redis.acked == [ACK]


class PurgeRedis(FakeRedis):
    def __init__(self, jobs, oldest_pending=None):
        super().__init__()
        self.jobs = jobs
        self.oldest_pending = oldest_pending
        self.expired, self.trimmed, self.deleted = {}, None, []

    def scan_iter(self, match, count):
        return iter(list(self.jobs))

    def ttl(self, key):
        return self.expired.get(key, -1)

    def hmget(self, key, *fields):
        return [self.jobs[key].get(field) for field in fields]

    def get(self, key):
        return {"order_job:1": "fini", "order_job:2": "actif", "order_job:3": "autre"}[key]

    def expire(self, key, seconds):
        self.expired[key] = seconds

    def xinfo_groups(self, _stream):
        return [{"name": GROUP, "last-delivered-id": "9-0"}]

    def xpending(self, _stream, _group):
        return {"min": self.oldest_pending}

    def xtrim(self, _stream, minid, approximate):
        assert approximate is False
        self.trimmed = minid

    def xinfo_consumers(self, _stream, _group):
        day = 24 * 3600 * 1000
        return [
            {"name": "mort", "pending": 0, "idle": 2 * day},
            {"name": "mort-avec-job", "pending": 1, "idle": 2 * day},
            {"name": "vivant", "pending": 0, "idle": 10},
        ]

    def xgroup_delconsumer(self, _stream, _group, name):
        self.deleted.append(name)


def test_purge_only_expires_finished_jobs_and_dead_workers():
    redis = PurgeRedis({
        "job:fini": {"status": "completed", "order_id": "1"},
        "job:actif": {"status": "processing", "order_id": "2"},
        "job:ancien": {"status": "failed", "order_id": "3"},
    })

    JobQueue(redis).purge()

    assert set(redis.expired) == {"job:fini", "order_job:1", "job:ancien"}
    assert redis.deleted == ["mort"]
    assert redis.trimmed == "9-0"


def test_purge_keeps_messages_not_yet_acknowledged():
    redis = PurgeRedis({}, oldest_pending="4-0")

    JobQueue(redis).purge()

    assert redis.trimmed == "4-0"
