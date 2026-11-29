# Redis Sentinel topology

Compose runs one password-protected Redis primary, two password-protected
replicas, and three Sentinels monitoring the `concert-master` group with a
quorum of two. The dispatchers discover the writable primary through all three
Sentinel endpoints; they do not connect to a fixed Redis host.

The primary keeps using the existing `redis_data` volume. Replicas and
Sentinels have separate persistent volumes. Sentinel configuration is written
once and retained so discovered failover state survives container restarts.
Redis uses a private, static-address subnet so Sentinels can continue detecting
the primary when its container is stopped and Docker DNS no longer resolves
its service name.

The Redis password must be identical for the primary, replicas, Sentinels, and
dispatchers. Each Redis node also configures this password as `masterauth`, so
an existing primary can authenticate to the promoted primary after Sentinel
demotes it to a replica. The Compose default is for local development; set
`REDIS_PASSWORD` in `.env` for a deployment. Redis nodes use the existing
localhost-only port mapping for development; Sentinel ports remain internal to
the Compose network.
