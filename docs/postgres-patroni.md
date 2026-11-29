# PostgreSQL Patroni topology

Compose runs two PostgreSQL 17 nodes managed by Patroni, three etcd members
for the leader election, and an Nginx TCP router. The router polls each
Patroni `/primary` endpoint and reloads its upstream when leadership changes.
The API and worker connect only to `postgres-router:5432`; etcd and Patroni's
REST API are not published on the host.

The existing `postgres_data` volume is reused by the `postgres` Patroni node,
so replacing the standalone container preserves the current database. The
replica and etcd members use separate named volumes. Do not run
`docker compose down -v` when upgrading or restarting this stack.

For a fresh data volume, Patroni initializes PostgreSQL and runs the SQL files
in `storage/postgres-cluster` on the first leader. Existing databases receive
the idempotent API request-key migration at API startup. The request keys make
order creation, registration, and event creation safe to retry when a
connection drops after commit.

The Patroni node configuration manages `pg_hba.conf` on both existing and new
nodes, including authenticated replication connections between the Docker
network members.

The API retries transient connection errors on reads, pool acquisition, and
idempotent writes for up to 20 attempts. Order transactions use a stable
request key across retries to prevent duplicate orders or ticket deductions.
The worker reconnects and retries database operations with bounded
exponential backoff; PDF-path updates are idempotent.

Set `POSTGRES_DB`, `POSTGRES_USER`, and `POSTGRES_PASSWORD` consistently in
`.env` before first initialization. The Compose defaults are for local
development. Both Patroni nodes use the configured PostgreSQL superuser for
replication and rewind authentication; use a dedicated least-privilege
replication role before deploying outside a trusted development network.

To inspect the cluster, use Patroni's CLI from either node:

```powershell
docker compose exec postgres patronictl -c /etc/patroni.yml list
```

The active router target is available at
`/var/run/postgres-router-primary` inside `postgres-router`. A controlled
failover can be tested by stopping the current leader container and checking
that the router target changes and both the API and worker reconnect.
