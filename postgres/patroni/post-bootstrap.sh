#!/bin/sh
set -eu

: "${POSTGRES_DB:?POSTGRES_DB must be set}"
: "${POSTGRES_USER:?POSTGRES_USER must be set}"
: "${POSTGRES_PASSWORD:?POSTGRES_PASSWORD must be set}"

export PGHOST=127.0.0.1
export PGPORT=5432
export PGUSER="$POSTGRES_USER"
export PGPASSWORD="$POSTGRES_PASSWORD"

if [ "$POSTGRES_DB" != "postgres" ]; then
    createdb --maintenance-db=postgres --owner="$POSTGRES_USER" "$POSTGRES_DB"
fi

for migration in /docker-entrypoint-initdb.d/*.sql; do
    [ -f "$migration" ] || continue
    psql --dbname="$POSTGRES_DB" --set=ON_ERROR_STOP=1 --file="$migration"
done
