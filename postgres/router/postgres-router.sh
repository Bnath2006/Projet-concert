#!/bin/sh
set -eu

write_config() {
    target="$1"
    module_path="$(find /usr/lib/nginx/modules /etc/nginx/modules -name ngx_stream_module.so -print -quit 2>/dev/null || true)"
    module_line=""
    if [ -n "$module_path" ]; then
        module_line="load_module $module_path;"
    elif ! nginx -V 2>&1 | grep -q -- '--with-stream'; then
        echo "Nginx was built without the stream module" >&2
        return 1
    fi

    cat > /etc/nginx/nginx.conf <<EOF
$module_line
worker_processes auto;
pid /var/run/nginx.pid;
events {
    worker_connections 1024;
}
stream {
    resolver 127.0.0.11 valid=1s ipv6=off;
    server {
        listen 5432;
        proxy_connect_timeout 3s;
        proxy_timeout 1h;
        set \$postgres_primary $target;
        proxy_pass \$postgres_primary:5432;
    }
}
EOF
}

route_file=/var/run/postgres-router-primary
: > "$route_file"

write_config 127.0.0.1
nginx -t
nginx -g 'daemon off;' &
nginx_pid=$!
trap 'nginx -s quit >/dev/null 2>&1 || true; wait "$nginx_pid" || true' INT TERM

while kill -0 "$nginx_pid" 2>/dev/null; do
    for candidate in postgres postgres-replica; do
        if wget -q -T 2 -O /dev/null "http://$candidate:8008/primary" 2>/dev/null; then
            current=""
            if [ -f "$route_file" ]; then
                current="$(cat "$route_file")"
            fi
            if [ "$candidate" != "$current" ]; then
                write_config "$candidate"
                if nginx -t && nginx -s reload; then
                    printf '%s' "$candidate" > "$route_file"
                    echo "Routed PostgreSQL connections to Patroni leader $candidate"
                else
                    echo "Could not route PostgreSQL connections to Patroni leader $candidate" >&2
                fi
            fi
            break
        fi
    done
    sleep 2
done

wait "$nginx_pid"
