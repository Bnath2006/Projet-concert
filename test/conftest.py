import tempfile
import sys
from pathlib import Path

from grpc_tools import protoc


ROOT = Path(__file__).resolve().parents[1]
API_SRC = ROOT / "api"
DISPATCHER_SRC = ROOT / "dispatcher" / "src"
WORKER_SRC = ROOT / "worker"
PROTO = ROOT / "dispatcher" / "proto" / "dispatcher.proto"

for path in (str(ROOT), str(API_SRC), str(DISPATCHER_SRC), str(WORKER_SRC)):
    if path not in sys.path:
        sys.path.insert(0, path)

GENERATED_PROTO = tempfile.TemporaryDirectory(prefix="concert-test-proto-")
if protoc.main(
    [
        "grpc_tools.protoc",
        f"-I{PROTO.parent}",
        f"--python_out={GENERATED_PROTO.name}",
        f"--grpc_python_out={GENERATED_PROTO.name}",
        str(PROTO),
    ]
) != 0:
    raise RuntimeError("Échec de génération des stubs gRPC pour les tests")
sys.path.insert(0, GENERATED_PROTO.name)
