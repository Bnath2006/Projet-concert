# RustFS distributed cluster

Compose starts four RustFS nodes with one persistent data volume per node.
Every node receives the same four-endpoint `RUSTFS_VOLUMES` configuration;
the `rustfs` Nginx service load-balances S3 requests and preserves the signed
request host and path. Only that load balancer publishes port 9000.
The Compose credential defaults are for local development; set strong
`RUSTFS_ACCESS_KEY` and `RUSTFS_SECRET_KEY` values before exposing the service.

The four containers share the dedicated `rustfs-network` so they can resolve
and reach one another directly for peer RPC. This local Compose topology
places all four nodes on one Docker host; it does not protect against loss of
that host. A production deployment should place the four nodes on separate
servers and use the same RustFS endpoint list and load-balancer behavior.

## Existing single-node data

RustFS persists the storage topology in its volume. Do not attach the existing
`rustfs_data` volume to one of the distributed nodes: the old volume is a
single-node pool and cannot be converted in place. The old volume is retained
and mounted only by the optional `rustfs-legacy` service:

```powershell
docker compose --profile rustfs-migration up -d rustfs-legacy
```

Existing ticket PDFs were copied from `http://rustfs-legacy:9000` to the
distributed endpoint `http://rustfs:9000` and byte-verified. Keep the legacy
volume as a rollback source until its retention is no longer needed. The
migration profile is not started by the normal Compose configuration. Never
use `docker compose down -v` during this migration.

## Verify

Check each node's liveness and the cluster's readiness:

```powershell
docker compose ps rustfs-node1 rustfs-node2 rustfs-node3 rustfs-node4 rustfs
Invoke-WebRequest -UseBasicParsing http://127.0.0.1:9000/health/ready
```

The existing S3 integration test can exercise PDF upload and download through
the load balancer by setting `RUN_RUSTFS_INTEGRATION=1` and pointing
`RUSTFS_ENDPOINT` at `http://127.0.0.1:9000`.
