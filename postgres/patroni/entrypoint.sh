#!/bin/sh
set -eu

PGDATA="${PGDATA:-/var/lib/postgresql/data}"

if [ "$(id -u)" -eq 0 ]; then
    chown postgres:postgres "$PGDATA"
    chmod 700 "$PGDATA"
    /opt/patroni/bin/python /usr/local/bin/render-patroni-config.py
    chown postgres:postgres /run/patroni.yml
    exec gosu postgres "$0" "$@"
fi

if [ "$#" -eq 0 ] || [ "$1" = "/etc/patroni.yml" ]; then
    set -- /run/patroni.yml
fi

exec patroni "$@"
