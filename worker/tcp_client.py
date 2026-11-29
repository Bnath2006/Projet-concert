"""Client TCP vers le dispatcher (via nlb-dispatcher).

Une requête = une connexion = une ligne JSON. Après une bascule du dispatcher,
il n'y a donc aucune connexion cassée à réparer : la suivante passe par le nouvel actif.
"""
import json
import os
import socket

HOST = os.getenv("DISPATCHER_HOST", "nlb-dispatcher")
PORT = int(os.getenv("DISPATCHER_TCP_PORT", "50052"))


class RemoteError(Exception):
    """Réponse d'erreur du dispatcher (code : UNAVAILABLE, FAILED_PRECONDITION...)."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code} {detail}".strip())
        self.code = code


def call(op: str, timeout: float = 5, **fields) -> dict:
    """Lève OSError si le réseau échoue, RemoteError si le dispatcher refuse."""
    message = {"op": op, **fields}
    with socket.create_connection((HOST, PORT), timeout=min(timeout, 5)) as sock:
        sock.settimeout(timeout)
        sock.sendall(json.dumps(message).encode() + b"\n")
        with sock.makefile("rb") as stream:
            data = stream.readline()

    if not data:
        raise ConnectionError("connexion fermée par le dispatcher")
    try:
        reply = json.loads(data)
    except ValueError:
        raise ConnectionError("réponse illisible du dispatcher")

    if not reply.get("ok"):
        raise RemoteError(reply.get("error", "UNKNOWN"), reply.get("detail", ""))
    return reply
