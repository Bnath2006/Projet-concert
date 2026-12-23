#!/usr/bin/env python3
"""
Tests automatisés de haute disponibilité Docker Compose.

Exécution :
    python test/test_HA.py --execute

Scénarios :
    1. Redis Sentinel
    2. PostgreSQL Patroni
    3. Dispatcher actif/passif
    4. RustFS (perte d'un nœud)
    5. Perte d'une instance API
    6. Mort d'un worker pendant un job
    7. Redémarrage du NLB dispatcher avec un dispatcher arrêté
    8. Perte d'un exemplaire de chaque NLB
    9. Rapport global PASS/FAIL
"""

import argparse
import os
import subprocess
import sys
import time
import urllib.request
import uuid
from collections.abc import Callable

__test__ = False

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

RESULTS = []
STOPPED = set()
SYNTHETIC_ORDERS = []


def command(args, timeout=45, check=True):
    result = subprocess.run(
        args,
        cwd=ROOT,
        text=True,
        encoding="utf-8",
        errors="replace",
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=timeout,
    )

    if check and result.returncode:
        raise RuntimeError(
            f"Commande échouée : {' '.join(args)}\n{result.stdout}"
        )

    return result.stdout.strip()


def compose(*args, timeout=45, check=True):
    return command(
        ["docker", "compose", *args],
        timeout=timeout,
        check=check,
    )


def container_python(service, code, timeout=30):
    return compose(
        "exec", "-T", service,
        "python", "-c", code,
        timeout=timeout,
    )


def wait_until(description, predicate, timeout=60):
    deadline = time.monotonic() + timeout
    last_error = None

    while time.monotonic() < deadline:
        try:
            if predicate():
                return
        except Exception as error:
            last_error = error

        time.sleep(2)

    detail = f" (dernière erreur : {last_error})" if last_error else ""

    raise RuntimeError(
        f"Délai dépassé : {description}{detail}"
    )


def record(name, action):
    print(f"\n=== {name} ===", flush=True)

    try:
        detail = action()
        RESULTS.append((name, True, detail))
        print(f"PASS - {detail}")

    except Exception as error:
        RESULTS.append((name, False, str(error)))
        print(f"FAIL - {error}")


def stop(service):
    compose("stop", service)
    STOPPED.add(service)


def start(service):
    compose("start", service)
    STOPPED.discard(service)


# --------------------------------------------------
# REDIS SENTINEL
# --------------------------------------------------

REDIS_SERVICE_BY_IP = {
    "10.77.0.10": "redis-primary",
    "10.77.0.11": "redis-replica-1",
    "10.77.0.12": "redis-replica-2",
}


def redis_sentinel_state():
    """Retourne (ip_master, nombre_de_replicas_saines) vu par Sentinel."""

    code = """
import os
from redis.sentinel import Sentinel

addresses = [
    tuple((p.rsplit(':', 1)[0], int(p.rsplit(':', 1)[1])))
    for p in os.environ['REDIS_SENTINELS'].split(',')
]

password = os.environ['REDIS_PASSWORD']

sentinel = Sentinel(
    addresses,
    password=password,
    sentinel_kwargs={'password': password, 'socket_timeout': 2},
    socket_timeout=2,
)

name = os.getenv('REDIS_MASTER_NAME', 'concert-master')

master = sentinel.discover_master(name)
slaves = sentinel.discover_slaves(name)

print(master[0], len(slaves))
"""

    host, count = container_python(
        "dispatcher-a", code, timeout=30
    ).splitlines()[-1].split()

    return host, int(count)


def redis_master():
    return redis_sentinel_state()[0]


def new_order_id():
    order_id = int(time.time() * 1000) + len(SYNTHETIC_ORDERS)
    SYNTHETIC_ORDERS.append(order_id)
    return order_id


def submit_job(order_id):

    code = f"""
import grpc
import dispatcher_pb2
import dispatcher_pb2_grpc

channel = grpc.insecure_channel('nlb-dispatcher:50051')

stub = dispatcher_pb2_grpc.DispatcherServiceStub(channel)

response = stub.SubmitJob(
    dispatcher_pb2.SubmitJobRequest(order_id={order_id}),
    timeout=5
)

print(response.job_id)
channel.close()
"""

    return container_python(
        "api", code, timeout=12
    ).splitlines()[-1]


def test_redis():

    # Le master n'est pas toujours "redis-primary" : après une première
    # bascule, c'est un des réplicas. On attend que le cluster soit sain
    # (1 master + 2 réplicas) puis on arrête le master ACTUEL.
    wait_until(
        "cluster Redis sain (2 réplicas)",
        lambda: redis_sentinel_state()[1] >= 2,
        timeout=120,
    )

    before = redis_master()
    victim = REDIS_SERVICE_BY_IP.get(before)

    if victim is None:
        raise RuntimeError(f"Master Redis inconnu : {before}")

    stop(victim)

    try:

        wait_until(
            "promotion Redis",
            lambda: redis_master() != before,
            timeout=90,
        )

        promoted = redis_master()

        order_id = new_order_id()

        wait_until(
            "soumission d'un job après bascule Redis",
            lambda: bool(submit_job(order_id)),
            timeout=45,
        )

        return (
            f"Ancien primaire : {before} ({victim}); "
            f"Nouveau primaire : {promoted}; "
            f"job soumis avec succès"
        )

    finally:
        start(victim)

        # l'ancien master doit revenir comme réplica avant le test suivant
        try:
            wait_until(
                "retour de l'ancien master Redis en réplica",
                lambda: redis_sentinel_state()[1] >= 2,
                timeout=120,
            )
        except RuntimeError as error:
            print(f"ATTENTION : {error}")


# --------------------------------------------------
# POSTGRESQL PATRONI
# --------------------------------------------------

def patroni_is_primary(service):
    result = compose(
        "exec", "-T",
        "postgres-router",
        "sh", "-c",
        f"wget -q -T 2 -O /dev/null http://{service}:8008/primary "
        "&& echo PRIMARY || echo NOT_PRIMARY",
        check=False,
    )

    return result.splitlines()[-1:] == ["PRIMARY"]


def patroni_has_role(service, role):
    result = compose(
        "exec", "-T",
        "postgres-router",
        "sh", "-c",
        f"wget -q -T 2 -O /dev/null http://{service}:8008/{role} "
        "&& echo YES || echo NO",
        check=False,
    )

    return result.splitlines()[-1:] == ["YES"]


POSTGRES_PROBE_PSYCOPG2 = """
import os
import uuid
import psycopg2

conn = psycopg2.connect(
    host=os.getenv('PGHOST', 'postgres-router'),
    port=os.getenv('PGPORT', '5432'),
    dbname=os.environ['PGDATABASE'],
    user=os.environ['PGUSER'],
    password=os.environ['PGPASSWORD'],
    connect_timeout=5,
    sslmode='disable',
)

try:
    with conn, conn.cursor() as cur:
        cur.execute(
            "CREATE TABLE IF NOT EXISTS ha_failover_probe ("
            "probe_id TEXT PRIMARY KEY, "
            "created_at TIMESTAMPTZ DEFAULT now())"
        )
        key = 'ha-' + uuid.uuid4().hex
        cur.execute(
            'INSERT INTO ha_failover_probe(probe_id) VALUES (%s)', (key,)
        )
        cur.execute(
            'SELECT count(*) FROM ha_failover_probe WHERE probe_id=%s', (key,)
        )
        assert cur.fetchone()[0] == 1
finally:
    conn.close()
"""


def postgres_probe(service):

    code = """
import asyncio
import os
import uuid
import asyncpg

async def main():

    conn = await asyncpg.connect(
        host=os.getenv('PGHOST', 'postgres-router'),
        port=int(os.getenv('PGPORT', '5432')),
        database=os.environ['PGDATABASE'],
        user=os.environ['PGUSER'],
        password=os.environ['PGPASSWORD'],
        timeout=5,
        ssl=False,
    )

    await conn.execute('''
        CREATE TABLE IF NOT EXISTS ha_failover_probe (
            probe_id TEXT PRIMARY KEY,
            created_at TIMESTAMPTZ DEFAULT now()
        )
    ''')

    key = 'ha-' + uuid.uuid4().hex

    await conn.execute(
        'INSERT INTO ha_failover_probe(probe_id) VALUES($1)',
        key,
    )

    count = await conn.fetchval(
        'SELECT count(*) FROM ha_failover_probe WHERE probe_id=$1',
        key,
    )

    await conn.close()

    assert count == 1

asyncio.run(main())
"""

    # le worker utilise psycopg2 (pas asyncpg) : on sonde avec son driver
    if service == "worker":
        code = POSTGRES_PROBE_PSYCOPG2

    container_python(service, code, timeout=15)
    return True


def postgres_router_ready(service):
    """Vrai quand une connexion complète via le routeur réussit."""
    return postgres_probe(service)


def test_postgres():

    leader = (
        "postgres"
        if patroni_is_primary("postgres")
        else "postgres-replica"
    )

    follower = (
        "postgres-replica"
        if leader == "postgres"
        else "postgres"
    )

    if not patroni_is_primary(leader):
        raise RuntimeError("Leader Patroni introuvable")

    stop(leader)

    try:

        wait_until(
            "bascule du routeur PostgreSQL",
            lambda: patroni_is_primary(follower),
            timeout=90,
        )

        # /primary répond 200 avant que HAProxy ait validé le nouveau
        # leader (inter 2s, rise 2 : ~4 s) : on réessaie jusqu'à ce que
        # les connexions passent réellement par le routeur.
        for client in ("api", "worker"):
            wait_until(
                f"connexion PostgreSQL via le routeur depuis {client}",
                lambda client=client: postgres_router_ready(client),
                timeout=60,
            )

        return (
            f"Leader arrêté : {leader}; "
            f"Nouveau leader : {follower}; "
            f"API et worker reconnectés"
        )

    finally:
        start(leader)

        # l'ancien leader doit revenir comme réplica avant le test suivant
        try:
            wait_until(
                "retour de l'ancien leader en réplica",
                lambda: patroni_has_role(leader, "replica"),
                timeout=120,
            )
        except RuntimeError as error:
            print(f"ATTENTION : {error}")


# --------------------------------------------------
# DISPATCHER
# --------------------------------------------------

def dispatcher_ping(service):

    code = """
import json
import socket

s = socket.create_connection(('127.0.0.1', 50052), timeout=1)

s.sendall(b'{"op":"ping"}\\n')

data = s.makefile('rb').readline()

s.close()

response = json.loads(data)

print(
    'READY'
    if response.get('ok') and response.get('status') == 'ready'
    else 'NOT_READY'
)
"""

    output = compose(
        "exec", "-T", service,
        "python", "-c", code,
        check=False,
        timeout=5,
    )

    return output.splitlines()[-1:] == ["READY"]


def get_order_job(order_id):

    code = f"""
import grpc
import dispatcher_pb2
import dispatcher_pb2_grpc

channel = grpc.insecure_channel('nlb-dispatcher:50051')

stub = dispatcher_pb2_grpc.DispatcherServiceStub(channel)

response = stub.GetOrderJobStatus(
    dispatcher_pb2.GetOrderJobStatusRequest(order_id={order_id}),
    timeout=5
)

print(response.job_id)

channel.close()
"""

    return container_python(
        "api", code, timeout=12
    ).splitlines()[-1]


def test_dispatcher():

    active = next(
        (
            service
            for service in ("dispatcher-a", "dispatcher-b")
            if dispatcher_ping(service)
        ),
        None,
    )

    if active is None:
        raise RuntimeError("Aucun dispatcher actif")

    passive = (
        "dispatcher-b"
        if active == "dispatcher-a"
        else "dispatcher-a"
    )

    compose("kill", "-s", "SIGKILL", active)
    STOPPED.add(active)

    try:
        return check_dispatcher_takeover(active, passive)

    finally:
        start(active)


def check_dispatcher_takeover(active, passive):

    wait_until(
        "activation du dispatcher secondaire",
        lambda: dispatcher_ping(passive),
        timeout=45,
    )

    order_id = new_order_id()

    wait_until(
        "soumission du job pendant la bascule",
        lambda: bool(submit_job(order_id)),
        timeout=45,
    )

    first = submit_job(order_id)
    second = submit_job(order_id)

    if first != second:
        raise RuntimeError(
            "Deux jobs différents créés pour la même commande"
        )

    visible = get_order_job(order_id)

    if visible != first:
        raise RuntimeError("Job perdu après bascule")

    return (
        f"{active} arrêté; "
        f"{passive} actif; "
        f"job conservé sans doublon : {first}"
    )


# --------------------------------------------------
# RUSTFS
# --------------------------------------------------

def test_rustfs():

    node = "rustfs-node4"

    key = f"ha-probes/{uuid.uuid4().hex}.pdf"

    stop(node)

    code = f"""
import os
import boto3

from botocore.config import Config

client = boto3.client(
    's3',
    endpoint_url=os.environ['RUSTFS_ENDPOINT'],
    aws_access_key_id=os.environ['RUSTFS_ACCESS_KEY'],
    aws_secret_access_key=os.environ['RUSTFS_SECRET_KEY'],
    region_name='us-east-1',
    config=Config(
        s3={{'addressing_style': 'path'}},
        connect_timeout=5,
        read_timeout=20,
    ),
)

bucket = os.getenv('RUSTFS_BUCKET', 'tickets')

payload = b'%PDF-1.4\\\\nHA-FAILOVER-PROBE\\\\n%%EOF\\\\n'

client.put_object(
    Bucket=bucket,
    Key={key!r},
    Body=payload,
    ContentType='application/pdf',
)

response = client.get_object(
    Bucket=bucket,
    Key={key!r},
)

downloaded = response['Body'].read()

assert downloaded == payload, 'PDF corrompu après téléchargement'

client.delete_object(
    Bucket=bucket,
    Key={key!r},
)

print('Upload et téléchargement réussis')
"""

    try:

        result = container_python(
            "worker", code, timeout=45
        )

        return (
            f"{node} arrêté; "
            f"{result.splitlines()[-1]}"
        )

    finally:
        start(node)


# --------------------------------------------------
# API
# --------------------------------------------------

def test_api():

    container = compose("ps", "-q", "api").split()[0]

    code = """
import urllib.request
for _ in range(20):
    with urllib.request.urlopen('http://api-nlb:8000/events/', timeout=10) as r:
        assert r.status == 200
print('OK')
"""

    command(["docker", "kill", container])

    try:
        # dispatcher-a n'est pas sur le réseau du NLB : on sonde depuis l'API restante
        survivor = next(
            c for c in compose("ps", "-q", "api").split() if c != container
        )
        command(["docker", "exec", survivor, "python", "-c", code], timeout=60)
        return "une API arrêtée; 20 requêtes sur 20 servies via api-nlb"

    finally:
        command(["docker", "start", container])


# --------------------------------------------------
# WORKER
# --------------------------------------------------

def test_worker():

    # Un faux worker prend le job puis ne donne plus signe de vie. Les vrais
    # workers sont arrêtés pendant ce temps pour qu'il soit sûr de l'obtenir.
    stop("worker")

    try:
        order_id = new_order_id()
        job_id = submit_job(order_id)

        code = f"""
import json, socket
while True:
    s = socket.create_connection(('nlb-dispatcher', 50052), timeout=5)
    s.settimeout(15)
    s.sendall(b'{{"op":"pull","worker_id":"ha-mort","wait_seconds":5}}\\n')
    job = json.loads(s.makefile('rb').readline())
    assert job.get('has_job'), job
    if job['job_id'] == {job_id!r}:
        break
print('PRIS')
"""
        container_python("dispatcher-a", code, timeout=60)

    finally:
        start("worker")

    status_code = f"""
import grpc, dispatcher_pb2, dispatcher_pb2_grpc
with grpc.insecure_channel('nlb-dispatcher:50051') as channel:
    job = dispatcher_pb2_grpc.DispatcherServiceStub(channel).GetJobStatus(
        dispatcher_pb2.GetJobStatusRequest(job_id={job_id!r}), timeout=5)
print(job.attempt, job.worker_id)
"""

    def taken_over():
        attempt, worker = container_python("api", status_code).splitlines()[-1].split()
        return int(attempt) == 2 and worker != "ha-mort"

    wait_until("reprise du job par un autre worker", taken_over, timeout=90)

    return f"job {job_id} repris par un autre worker (tentative 2)"


# --------------------------------------------------
# NLB DISPATCHER
# --------------------------------------------------

def test_dispatcher_nlb():

    stop("dispatcher-a")

    try:
        wait_until(
            "dispatcher-b actif",
            lambda: dispatcher_ping("dispatcher-b"),
            timeout=45,
        )
        compose("restart", "nlb-dispatcher")
        order_id = new_order_id()
        wait_until(
            "soumission d'un job après redémarrage du NLB",
            lambda: bool(submit_job(order_id)),
            timeout=45,
        )
        return "NLB redémarré avec dispatcher-a arrêté; job soumis"

    finally:
        start("dispatcher-a")


# --------------------------------------------------
# NLB REDONDÉS
# --------------------------------------------------

def test_nlb_pair():

    address = compose("port", "public-entry", "80").replace("0.0.0.0", "127.0.0.1")
    killed = []
    lost = 0

    def probe():
        # Une requête en cours au moment exact de la panne peut être perdue,
        # mais le service doit ensuite répondre sans aucune erreur.
        results = []
        for _ in range(20):
            try:
                with urllib.request.urlopen(
                    f"http://{address}/api/events/", timeout=10
                ) as response:
                    results.append(response.status == 200)
            except OSError:
                results.append(False)
        assert results.count(False) <= 1 and all(results[-10:]), results
        assert submit_job(new_order_id())
        return results.count(False)

    try:
        # Chaque exemplaire est perdu à son tour : aucun ne doit être indispensable.
        for index in (0, 1):
            for service in ("frontend-nlb", "api-nlb", "nlb-dispatcher"):
                container = sorted(compose("ps", "-aq", service).split())[index]
                command(["docker", "kill", container])
                killed.append(container)
            time.sleep(1)
            lost += probe()
            while killed:
                command(["docker", "start", killed[-1]])
                killed.pop()
            time.sleep(12)   # rafraîchissement DNS des Nginx (10 s au plus)

        return f"chaque NLB perdu tour à tour; {40 - lost} requêtes sur 40 servies, jobs acceptés"

    finally:
        for container in killed:
            command(["docker", "start", container], check=False)


# --------------------------------------------------
# NETTOYAGE
# --------------------------------------------------

def cleanup():

    for service in list(STOPPED):

        try:
            compose("start", service, check=False)

        except Exception as error:
            print(
                f"ATTENTION : redémarrage manuel de "
                f"{service} nécessaire : {error}"
            )

    compose(
        "up", "-d",
        "dispatcher-a",
        "dispatcher-b",
        check=False,
        timeout=90,
    )


# --------------------------------------------------
# RAPPORT GLOBAL
# --------------------------------------------------

def print_report():

    print("\n========== RAPPORT HA ==========")

    for name, success, detail in RESULTS:

        status = "PASS" if success else "FAIL"

        print(
            f"{status} | {name} | {detail}"
        )

    passed = sum(
        1 for _, success, _ in RESULTS if success
    )

    failed = len(RESULTS) - passed

    print("\nRésultat :")
    print(f"Scénarios réussis : {passed}")
    print(f"Scénarios échoués : {failed}")
    print(f"Total : {len(RESULTS)}")

    return 1 if failed else 0


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--execute",
        action="store_true",
        help="Autorise les arrêts temporaires des conteneurs",
    )

    parser.add_argument(
        "--skip",
        action="append",
        choices=(
            "redis", "postgres", "dispatcher", "rustfs",
            "api", "worker", "nlb", "nlb-pair",
        ),
        default=[],
    )

    args = parser.parse_args()

    if not args.execute:
        parser.error(
            "Utilise --execute pour autoriser les tests destructifs"
        )

    if not os.path.exists(
        os.path.join(ROOT, "docker-compose.yaml")
    ):
        print("docker-compose.yaml introuvable")
        return 2

    compose("up", "-d", timeout=300)

    scenarios = [
        (
            "Redis Sentinel",
            "redis",
            test_redis,
        ),
        (
            "PostgreSQL Patroni",
            "postgres",
            test_postgres,
        ),
        (
            "Dispatcher actif/passif",
            "dispatcher",
            test_dispatcher,
        ),
        (
            "RustFS Erasure Coding",
            "rustfs",
            test_rustfs,
        ),
        ("Perte d'une API", "api", test_api),
        ("Mort d'un worker", "worker", test_worker),
        ("NLB dispatcher", "nlb", test_dispatcher_nlb),
        ("Perte d'un NLB de chaque type", "nlb-pair", test_nlb_pair),
    ]

    try:

        for name, key, action in scenarios:

            if key not in args.skip:
                record(name, action)

    finally:

        cleanup()

    return print_report()


if __name__ == "__main__":
    sys.exit(main())