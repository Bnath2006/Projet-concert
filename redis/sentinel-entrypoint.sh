#!/bin/sh
set -eu

CONFIG=/data/sentinel.conf

if [ ! -f "$CONFIG" ]; then
    cat > "${CONFIG}.tmp" <<EOF
port 26379
dir /data
sentinel monitor concert-master 10.77.0.10 6379 2
sentinel down-after-milliseconds concert-master 5000
sentinel failover-timeout concert-master 60000
sentinel parallel-syncs concert-master 1
EOF
else
    grep -v '^sentinel auth-pass concert-master ' "$CONFIG" > "${CONFIG}.tmp"
fi

escaped_password=$(printf '%s' "$REDIS_PASSWORD" | sed 's/\\/\\\\/g; s/"/\\"/g')
printf 'sentinel auth-pass concert-master "%s"\n' "$escaped_password" >> "${CONFIG}.tmp"
mv "${CONFIG}.tmp" "$CONFIG"

exec redis-server "$CONFIG" --sentinel