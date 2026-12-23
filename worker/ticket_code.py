"""Contenu signé du QR code d'un billet."""
import hashlib
import hmac
import os

SIGNATURE_LENGTH = 20   # 80 bits : impossible à deviner, et le QR reste facile à lire


def get_ticket_secret() -> bytes:
    secret = os.getenv("TICKET_SECRET", "").encode()
    if len(secret) < 32:
        raise RuntimeError("TICKET_SECRET doit contenir au moins 32 octets")
    return secret


def _signature(ticket_number: str) -> str:
    digest = hmac.new(get_ticket_secret(), ticket_number.encode(), hashlib.sha256)
    return digest.hexdigest()[:SIGNATURE_LENGTH].upper()


def ticket_code(ticket_number: str) -> str:
    """« 42-1-1 » devient « 42-1-1:SIGNATURE »."""
    return f"{ticket_number}:{_signature(ticket_number)}"


def is_valid_code(code: str) -> bool:
    """Vrai si le code a été signé avec TICKET_SECRET, sans modification."""
    ticket_number, _, signature = code.partition(":")
    return hmac.compare_digest(
        signature.encode(), _signature(ticket_number).encode()
    )
