import os
import subprocess
import textwrap
import time
from collections import Counter
from pathlib import Path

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


def _compose(*args: str, check: bool = True, timeout: float = 30):
    result = subprocess.run(
        ["docker", "compose", *args],
        cwd=ROOT,
        check=False,
        capture_output=True,
        text=True,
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
def test_sentinel_failover_keeps_dispatcher_accepting_jobs():
    original_master = _wait_for_master(previous_master=None, timeout=10)
    stopped_service = REDIS_SERVICES.get(original_master)
    assert stopped_service is not None, (
        f"Adresse Redis inconnue rapportée par Sentinel : {original_master}"
    )

    _submit_job(order_id=time.time_ns(), timeout=15)

    stopped = False
    try:
        _compose("stop", stopped_service)
        stopped = True

        promoted_master = _wait_for_master(
            previous_master=original_master,
            timeout=45,
        )
        assert promoted_master in REDIS_SERVICES

        _submit_job(order_id=time.time_ns(), timeout=45)
    finally:
        if stopped:
            _compose("start", stopped_service)
            _wait_for_redis_service(stopped_service)
