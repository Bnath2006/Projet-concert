# API and frontend scaling

Compose starts two API replicas and two frontend replicas by default.
`frontend-nlb` is the public entry point on `http://127.0.0.1:8080` and
distributes requests across the frontend containers. The frontend containers
send `/api/` requests to the private `api-nlb`, which distributes them across
the API containers. The API containers do not publish a host port.

Both Nginx load balancers use Docker's embedded DNS resolver and dynamically
refresh their upstreams, so replacing or scaling a service does not leave
Nginx pinned to an old container IP. Nginx 1.27.3 or newer is required for
dynamic upstream resolution.

To increase the replica counts:

```powershell
docker compose up -d --scale api=3 --scale frontend=3
```

The public NLB remains bound to localhost by default. Change its host binding
in `docker-compose.yaml` only when the application should be reachable from
other machines.
