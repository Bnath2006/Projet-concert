import os
from pathlib import Path

import yaml

config_path = Path("/etc/patroni.yml")
config = yaml.safe_load(config_path.read_text(encoding="utf-8"))

config["scope"] = os.environ["PATRONI_SCOPE"]
config["name"] = os.environ["PATRONI_NAME"]
config["etcd3"]["hosts"] = [
    host.strip()
    for host in os.environ["PATRONI_ETCD3_HOSTS"].split(",")
    if host.strip()
]
config["restapi"]["listen"] = os.environ["PATRONI_RESTAPI_LISTEN"]
config["restapi"]["connect_address"] = os.environ["PATRONI_RESTAPI_CONNECT_ADDRESS"]
config["postgresql"]["listen"] = os.environ["PATRONI_POSTGRESQL_LISTEN"]
config["postgresql"]["connect_address"] = os.environ[
    "PATRONI_POSTGRESQL_CONNECT_ADDRESS"
]
config["postgresql"]["data_dir"] = os.environ["PATRONI_POSTGRESQL_DATA_DIR"]

for role in ("superuser", "replication", "rewind"):
    config["postgresql"]["authentication"][role] = {
        "username": os.environ[
            f"PATRONI_POSTGRESQL_AUTHENTICATION_{role.upper()}_USERNAME"
        ],
        "password": os.environ[
            f"PATRONI_POSTGRESQL_AUTHENTICATION_{role.upper()}_PASSWORD"
        ],
    }

rendered_path = Path("/run/patroni.yml")
rendered_path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
rendered_path.chmod(0o600)
