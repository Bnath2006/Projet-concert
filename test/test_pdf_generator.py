from datetime import datetime, timezone
import re
import zlib

import pytest

from pdf_generator import generate_pdf


@pytest.fixture(autouse=True)
def ticket_secret(monkeypatch):
    monkeypatch.setenv("TICKET_SECRET", "test-ticket-secret-of-at-least-32-bytes")


def _pdf_content(pdf: bytes) -> bytes:
    content = bytearray()
    for stream in re.findall(rb"stream\r?\n(.*?)\r?\nendstream", pdf, re.DOTALL):
        try:
            # decompressobj : accepte un flux dont la regex a retiré un « \r » final.
            content.extend(zlib.decompressobj().decompress(stream))
        except zlib.error:
            content.extend(stream)
    return bytes(content)


def test_generated_pdf_starts_with_order_summary_and_keeps_each_ticket():
    pdf = generate_pdf(
        {
            "id": 42,
            "lines": [
                {
                    "line_id": 1,
                    "quantity": 2,
                    "unit_price": 20.0,
                    "ticket_name": "Standard",
                    "event_name": "Concert A",
                    "location": "Paris",
                    "event_date": datetime(2030, 1, 1, tzinfo=timezone.utc),
                },
                {
                    "line_id": 2,
                    "quantity": 1,
                    "unit_price": 30.0,
                    "ticket_name": "VIP",
                    "event_name": "Concert B",
                    "location": "Lyon",
                    "event_date": datetime(2030, 2, 1, tzinfo=timezone.utc),
                },
            ],
        }
    )
    content = _pdf_content(pdf)

    assert re.search(rb"/Count\s+4\b", pdf)
    assert b"R\xe9capitulatif de la commande" in content
    assert b"42" in content
    assert b"Nombre de billets : 3" in content
    assert b"Montant total : 70,00 \x80" in content
    assert b"Concert A" in content
    assert b"Concert B" in content
    assert content.index(b"R\xe9capitulatif de la commande") < content.index(
        b"42-1-1"
    )
    assert b"42-1-1" in content
    assert b"42-1-2" in content
    assert b"42-2-1" in content


def test_longest_names_keep_each_ticket_on_one_page():
    pdf = generate_pdf(
        {
            "id": 1,
            "lines": [
                {
                    "line_id": 1,
                    "quantity": 2,
                    "unit_price": 20.0,
                    # Longueurs maximales de la base, avec la lettre la plus large.
                    "ticket_name": "W" * 100,
                    "event_name": "W" * 255,
                    "location": "W" * 255,
                    "event_date": datetime(2030, 1, 1, tzinfo=timezone.utc),
                }
            ],
        }
    )

    assert re.search(rb"/Count\s+3\b", pdf)


def test_french_typography_is_not_replaced_by_question_marks():
    pdf = generate_pdf(
        {
            "id": 1,
            "lines": [
                {
                    "line_id": 1,
                    "quantity": 1,
                    "unit_price": 20.0,
                    "ticket_name": "Fosse",
                    "event_name": "L’œuvre",
                    "location": "Paris",
                    "event_date": datetime(2030, 1, 1, tzinfo=timezone.utc),
                }
            ],
        }
    )

    assert "L’œuvre — Fosse".encode("cp1252") in _pdf_content(pdf)
    assert b"/WinAnsiEncoding" in pdf
