from decimal import Decimal
from zoneinfo import ZoneInfo

from fpdf import FPDF

PARIS = ZoneInfo("Europe/Paris")


def _safe(text) -> str:
    """Les polices de base de FPDF sont en latin-1 : on remplace le reste par '?'."""
    return str(text).encode("latin-1", "replace").decode("latin-1")


def generate_pdf(order: dict) -> bytes:
    """Une page récapitulative, puis une page par billet."""
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 18)
    pdf.cell(
        0,
        14,
        _safe("Récapitulatif de la commande"),
        new_x="LMARGIN",
        new_y="NEXT",
    )

    total_tickets = sum(line["quantity"] for line in order["lines"])
    total_price = sum(
        (Decimal(str(line["unit_price"])) * line["quantity"] for line in order["lines"]),
        Decimal("0"),
    )
    pdf.set_font("Helvetica", size=12)
    for text in (
        f"Commande n° {order['id']}",
        f"Nombre de billets : {total_tickets}",
        f"Montant total : {total_price:.2f} EUR",
    ):
        pdf.cell(0, 10, _safe(text), new_x="LMARGIN", new_y="NEXT")

    pdf.ln(3)
    for line in order["lines"]:
        date = line["event_date"].astimezone(PARIS)
        line_total = Decimal(str(line["unit_price"])) * line["quantity"]
        details = [
            f"{line['event_name']} — {line['ticket_name']} x {line['quantity']}",
            f"Date : {date:%d/%m/%Y} à {date:%H:%M}",
            f"Lieu : {line['location'] or '-'}",
            f"Sous-total : {line_total:.2f} EUR",
        ]
        pdf.set_font("Helvetica", "B", 12)
        pdf.multi_cell(0, 8, _safe(details[0]), new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", size=11)
        for text in details[1:]:
            pdf.multi_cell(0, 7, _safe(text), new_x="LMARGIN", new_y="NEXT")
        pdf.ln(3)

    for line in order["lines"]:
        date = line["event_date"].astimezone(PARIS)
        for n in range(1, line["quantity"] + 1):
            pdf.add_page()
            pdf.set_font("Helvetica", "B", 18)
            pdf.cell(0, 14, _safe(line["event_name"]), new_x="LMARGIN", new_y="NEXT")

            pdf.set_font("Helvetica", size=12)
            rows = [
                f"Billet n° {order['id']}-{line['line_id']}-{n}",
                f"Type : {line['ticket_name']} ({n}/{line['quantity']})",
                f"Date : {date:%d/%m/%Y}",
                f"Heure : {date:%H:%M}",
                f"Lieu : {line['location'] or '-'}",
                f"Prix : {line['unit_price']:.2f} EUR",
            ]
            for text in rows:
                pdf.cell(0, 10, _safe(text), new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())