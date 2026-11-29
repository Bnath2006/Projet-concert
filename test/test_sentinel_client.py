import importlib.util
from pathlib import Path
from unittest.mock import Mock

import pytest


DISPATCHER_MAIN = (
    Path(__file__).resolve().parents[1]
    / "dispatcher"
    / "src"
    / "main.py"
)
SPEC = importlib.util.spec_from_file_location(
    "dispatcher_main_for_tests",
    DISPATCHER_MAIN,
)
dispatcher_main = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(dispatcher_main)


def test_make_redis_discovers_master_through_all_configured_sentinels(monkeypatch):
    client = Mock()
    sentinel_instances = []

    class FakeSentinel:
        def __init__(self, addresses, **kwargs):
            self.addresses = addresses
            self.kwargs = kwargs
            sentinel_instances.append(self)

        def master_for(self, master_name):
            self.master_name = master_name
            return client

    monkeypatch.setattr(dispatcher_main, "Sentinel", FakeSentinel)
    monkeypatch.setenv(
        "REDIS_SENTINELS",
        "sentinel-a:26379,sentinel-b:26379,sentinel-c:26379",
    )
    monkeypatch.setenv("REDIS_MASTER_NAME", "concert-master")
    monkeypatch.setenv("REDIS_PASSWORD", "redis-test-password")

    result = dispatcher_main.make_redis(socket_timeout=5)

    assert result is client
    sentinel = sentinel_instances[0]
    assert sentinel.addresses == [
        ("sentinel-a", 26379),
        ("sentinel-b", 26379),
        ("sentinel-c", 26379),
    ]
    assert sentinel.master_name == "concert-master"
    assert sentinel.kwargs["password"] == "redis-test-password"
    assert sentinel.kwargs["socket_timeout"] == 5


def test_make_redis_rejects_malformed_sentinel_addresses(monkeypatch):
    monkeypatch.setenv("REDIS_SENTINELS", "not-an-address")

    with pytest.raises(ValueError, match="Adresse Sentinel invalide"):
        dispatcher_main.make_redis(socket_timeout=2)
