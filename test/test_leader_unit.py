from jobs import JobQueue
from leader import LEADER_KEY, RELEASE_SCRIPT, RENEW_SCRIPT, TTL_MS, LeaderElection


class FakeRedis:
    def __init__(self, acquired=True, renewed=True):
        self.acquired = acquired
        self.renewed = renewed
        self.evaluated = []

    def set(self, key, value, nx, px):
        assert key == LEADER_KEY
        assert nx is True
        assert px == TTL_MS
        return self.acquired

    def eval(self, script, numkeys, *args):
        self.evaluated.append((script, args))
        if script == RENEW_SCRIPT:
            return 1 if self.renewed else 0
        if script == RELEASE_SCRIPT:
            return 1
        raise AssertionError("script Redis inattendu")


class QueueStub:
    def __init__(self):
        self.active = False

    def activate(self):
        self.active = True

    def deactivate(self):
        self.active = False


def test_dispatcher_becomes_active_when_lock_is_acquired():
    redis = FakeRedis(acquired=True)
    queue = QueueStub()
    election = LeaderElection(redis, queue.activate, queue.deactivate)

    election._try_acquire()

    assert election.is_leader is True
    assert queue.active is True


def test_dispatcher_stays_passive_when_lock_is_taken():
    redis = FakeRedis(acquired=False)
    queue = QueueStub()
    election = LeaderElection(redis, queue.activate, queue.deactivate)

    election._try_acquire()

    assert election.is_leader is False
    assert queue.active is False


def test_lost_lease_demotes_dispatcher():
    redis = FakeRedis(renewed=False)
    queue = QueueStub()
    election = LeaderElection(redis, queue.activate, queue.deactivate)

    election.is_leader = True
    election._renew()

    assert election.is_leader is False
    assert queue.active is False


def test_successful_renew_keeps_dispatcher_active():
    redis = FakeRedis(renewed=True)
    queue = QueueStub()
    election = LeaderElection(redis, queue.activate, queue.deactivate)

    election.is_leader = True
    queue.activate()
    election._renew()

    assert election.is_leader is True
    assert queue.active is True
