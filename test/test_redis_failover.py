import json
import os
import subprocess
import textwrap
import time
from collections import Counter
from pathlib import Path
from typing import Any

import pytest


ROOT = Path(__file__).resolve().parents[1]
SENTINEL_SERVICES = (
    "redis-sentinel-1",
    "redis-sentinel-2",
    "redis-sentinel-3",
)
REDIS_SERVICES = {
    ("10.77.0.10", "6379"): "redis-primary",
    ("10.77.0.11", "6379"): "redis-replica-1",
    ("10.77.0.12", "6379"): "redis-replica-2",
}

SENTINEL_QUERY = (
    "for sentinel in redis-sentinel-1 redis-sentinel-2 redis-sentinel-3; do "
    "reply=$(redis-cli --raw -h \"$sentinel\" -p 26379 "
    "SENTINEL get-master-addr-by-name concert-master 2>/dev/null); "
    "address=$(printf '%s\\n' \"$reply\" | sed -n '1p'); "
    "port=$(printf '%s\\n' \"$reply\" | sed -n '2p'); "
    "printf '%s %s %s\\n' \"$sentinel\" \"$address\" \"$port\"; "
    "done"
)

SUBMIT_JOB_SCRIPT = textwrap.dedent(
    """\
    import sys
    import time

    import grpc
    import dispatcher_pb2
    import dispatcher_pb2_grpc

    order_id = int(sys.argv[1])
    deadline = time.monotonic() + float(sys.argv[2])
    last_error = "aucune réponse"

    with grpc.insecure_channel("nlb-dispatcher:50051") as channel:
        stub = dispatcher_pb2_grpc.DispatcherServiceStub(channel)
        while time.monotonic() < deadline:
            try:
                submitted = stub.SubmitJob(
                    dispatcher_pb2.SubmitJobRequest(order_id=order_id),
                    timeout=2,
                )
                if not submitted.job_id:
                    raise RuntimeError("SubmitJob n'a pas renvoyé de job_id")

                status = stub.GetJobStatus(
                    dispatcher_pb2.GetJobStatusRequest(job_id=submitted.job_id),
                    timeout=2,
                )
                if status.order_id != order_id or status.job_id != submitted.job_id:
                    raise RuntimeError("Le job soumis est introuvable ou incohérent")
                if status.state == dispatcher_pb2.JOB_STATE_UNSPECIFIED:
                    raise RuntimeError("Le job soumis n'a pas d'état valide")

                print(submitted.job_id)
                break
            except grpc.RpcError as error:
                last_error = f"{error.code().name}: {error.details()}"
                time.sleep(0.5)
        else:
            raise RuntimeError(f"SubmitJob n'a pas récupéré : {last_error}")
    """
)

API_GET_SCRIPT = textwrap.dedent(
    """\
    import sys
    import urllib.request

    with urllib.request.urlopen(
        f"http://127.0.0.1:8000{sys.argv[1]}",
        timeout=5,
    ) as response:
        print(response.read().decode())
    """
)

SET_EVENT_NAME_SCRIPT = textwrap.dedent(
    """\
    import asyncio
    import os
    import sys

    import asyncpg

    async def set_event_name():
        connection = await asyncpg.connect(
            host=os.environ["PGHOST"],
            port=int(os.environ["PGPORT"]),
            database=os.environ["PGDATABASE"],
            user=os.environ["PGUSER"],
            password=os.environ["PGPASSWORD"],
        )
        try:
            result = await connection.execute(
                "UPDATE events SET name = $1 WHERE id = $2",
                sys.argv[1],
                int(sys.argv[2]),
            )
        finally:
            await connection.close()

        if result != "UPDATE 1":
            raise RuntimeError(f"Événement non mis à jour : {result}")

    asyncio.run(set_event_name())
    """
)


def _compose(*args: str, check: bool = True, timeout: float = 30):
    result = subprocess.run(
        ["docker", "compose", *args],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )
    if check and result.returncode:
        raise AssertionError(
            f"docker compose {' '.join(args)} a échoué "
            f"(code {result.returncode})\n{result.stderr}\n{result.stdout}"
        )
    return result


def _sentinel_masters() -> Counter[tuple[str, str]]:
    result = _compose(
        "exec",
        "-T",
        SENTINEL_SERVICES[0],
        "sh",
        "-c",
        SENTINEL_QUERY,
    )
    observations = Counter()
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) == 3 and fields[1] and fields[2]:
            observations[(fields[1], fields[2])] += 1
    return observations


def _wait_for_master(
    previous_master: tuple[str, str] | None,
    timeout: float,
) -> tuple[str, str]:
    deadline = time.monotonic() + timeout
    last_observations: Counter[tuple[str, str]] = Counter()

    while time.monotonic() < deadline:
        last_observations = _sentinel_masters()
        for master, count in last_observations.most_common():
            if count >= 2 and master != previous_master:
                return master
        time.sleep(0.5)

    raise AssertionError(
        "Les Sentinels n'ont pas atteint un quorum sur un nouveau primaire "
        f"avant le délai : {last_observations}"
    )


def _submit_job(order_id: int, timeout: float) -> None:
    _compose(
        "exec",
        "-T",
        "dispatcher-a",
        "python",
        "-c",
        SUBMIT_JOB_SCRIPT,
        str(order_id),
        str(timeout),
        timeout=timeout + 10,
    )


def _redis_command(service: str, *args: str, check: bool = True):
    return _compose(
        "exec",
        "-T",
        service,
        "sh",
        "-c",
        'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli --raw --no-auth-warning "$@"',
        "sh",
        *args,
        check=check,
    )


def _api_get(path: str):
    result = _compose(
        "exec",
        "-T",
        "api",
        "python",
        "-c",
        API_GET_SCRIPT,
        path,
    )
    return json.loads(result.stdout)


def _set_event_name(event_id: int, name: str) -> None:
    _compose(
        "exec",
        "-T",
        "api",
        "python",
        "-c",
        SET_EVENT_NAME_SCRIPT,
        name,
        str(event_id),
    )


def _wait_for_replicated_cache(
    key: str,
    expected_value: Any,
    timeout: float = 10,
) -> None:
    deadline = time.monotonic() + timeout
    last_values: dict[str, Any] = {}

    while time.monotonic() < deadline:
        for service in ("redis-replica-1", "redis-replica-2"):
            result = _redis_command(service, "GET", key, check=False)
            if result.returncode == 0:
                try:
                    last_values[service] = json.loads(result.stdout)
                except ValueError:
                    last_values[service] = result.stdout.strip()

        if all(
            last_values.get(service) == expected_value
            for service in ("redis-replica-1", "redis-replica-2")
        ):
            return
        time.sleep(0.25)

    raise AssertionError(
        f"Le cache {key} n'a pas été répliqué sur les deux réplicas : "
        f"{last_values}"
    )


def _wait_for_redis_service(service: str, timeout: float = 20) -> None:
    deadline = time.monotonic() + timeout
    ping = 'REDISCLI_AUTH="$REDIS_PASSWORD" redis-cli --no-auth-warning ping'
    while time.monotonic() < deadline:
        result = _compose(
            "exec",
            "-T",
            service,
            "sh",
            "-c",
            ping,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip() == "PONG":
            return
        time.sleep(0.5)

    raise AssertionError(f"Le service Redis {service} n'a pas redémarré")


@pytest.mark.skipif(
    os.getenv("RUN_REDIS_FAILOVER_TEST") != "1",
    reason="test destructif opt-in : définir RUN_REDIS_FAILOVER_TEST=1",
)
def test_sentinel_failover_preserves_api_cache_and_dispatcher_jobs():
    original_master = _wait_for_master(previous_master=None, timeout=10)
    stopped_service = REDIS_SERVICES.get(original_master)
    assert stopped_service is not None, (
        f"Adresse Redis inconnue rapportée par Sentinel : {original_master}"
    )

    _submit_job(order_id=time.time_ns(), timeout=15)

    events = _api_get("/events/?status=published")
    assert events, "Aucun concert publié n'est disponible pour tester le cache"
    event = events[0]
    event_id = event["id"]
    original_name = event["name"]
    cache_key = f"events:detail:{event_id}"

    _redis_command(stopped_service, "DEL", cache_key)
    cached_event = _api_get(f"/events/{event_id}")
    assert cached_event["name"] == original_name
    _wait_for_replicated_cache(cache_key, cached_event)

    stopped = False
    event_name_changed = False
    try:
        event_name_changed = True
        _set_event_name(event_id, f"failover-cache-probe-{time.time_ns()}")

        _compose("stop", stopped_service)
        stopped = True

        promoted_master = _wait_for_master(
            previous_master=original_master,
            timeout=45,
        )
        assert promoted_master in REDIS_SERVICES

        promoted_service = REDIS_SERVICES[promoted_master]
        promoted_cache = _redis_command(promoted_service, "GET", cache_key)
        assert json.loads(promoted_cache.stdout) == cached_event

        response_after_failover = _api_get(f"/events/{event_id}")
        assert response_after_failover == cached_event

        _submit_job(order_id=time.time_ns(), timeout=45)
    finally:
        try:
            if event_name_changed:
                _set_event_name(event_id, original_name)
        finally:
            if stopped:
                _compose("start", stopped_service)
                _wait_for_redis_service(stopped_service)
