FROM postgres:17

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-venv \
    && python3 -m venv /opt/patroni \
    && /opt/patroni/bin/pip install --no-cache-dir "patroni[etcd3,psycopg3]==4.0.6" \
    && rm -rf /var/lib/apt/lists/*

COPY postgres/patroni/patroni.yml /etc/patroni.yml
COPY postgres/patroni/render-config.py /usr/local/bin/render-patroni-config.py
COPY postgres/patroni/post-bootstrap.sh /usr/local/bin/patroni-post-bootstrap.sh
COPY postgres/patroni/entrypoint.sh /usr/local/bin/patroni-entrypoint.sh

RUN chmod 0755 /usr/local/bin/patroni-post-bootstrap.sh /usr/local/bin/patroni-entrypoint.sh

ENV PATH="/opt/patroni/bin:/usr/lib/postgresql/17/bin:${PATH}"

ENTRYPOINT ["/usr/local/bin/patroni-entrypoint.sh"]
CMD ["/etc/patroni.yml"]
