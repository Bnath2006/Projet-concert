# Monitoring

Compose runs Prometheus, cAdvisor, a Redis-backed dispatcher metrics endpoint,
Grafana, Patroni, and etcd scrapes. Grafana is available at
`http://127.0.0.1:3001`; the provisioned `Concert - Vue d'ensemble` dashboard
shows live container count, CPU and working-set memory by container, jobs
waiting to be claimed, the current Patroni and etcd leaders, and role changes
over the last 24 hours. Prometheus retains these samples for 15 days.
The role-change history starts with the first successful scrape; Prometheus
cannot reconstruct failovers from before these targets were added.

The `concert_jobs_waiting` gauge is the Redis Stream consumer group's
undelivered lag. If Redis is unavailable or Redis cannot determine that lag,
the exporter returns HTTP 503 so Prometheus marks the target down instead of
reporting a misleading zero.

Prometheus and cAdvisor are internal-only. Grafana is bound to localhost.
Prometheus joins the private PostgreSQL HA network to scrape Patroni on port
8008 and etcd metrics on port 2379; neither port is published on the host.
Set `GRAFANA_ADMIN_PASSWORD` in `.env` before sharing the machine or changing
the Grafana bind address. cAdvisor uses read-only access to the Docker daemon,
cgroups, and container data. Disk and disk I/O collectors are disabled because
Docker Desktop's containerd snapshotter does not expose the containerd socket
to cAdvisor; CPU, memory, names, and Compose labels remain available.
