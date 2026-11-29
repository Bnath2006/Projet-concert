#!/bin/sh
set -eu

CONFIG=/data/sentinel.conf

if [ ! -f "$CONFIG" ]; then
    cat > "$CONFIG" <<EOF
port 26379
dir /data
sentinel monitor concert-master 10.77.0.10 6379 2
sentinel auth-pass concert-master ${REDIS_PASSWORD}
sentinel down-after-milliseconds concert-master 5000
sentinel failover-timeout concert-master 60000
sentinel parallel-syncs concert-master 1
EOF
fi

exec redis-server "$CONFIG" --sentinel