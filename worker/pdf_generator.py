from zoneinfo import ZoneInfo

from fpdf import FPDF

PARIS = ZoneInfo("Europe/Paris")


def _safe(text) -> str:
    """Les polices de base de FPDF sont en latin-1 : on remplace le reste par '?'."""
    return str(text).encode("latin-1", "replace").decode("latin-1")


def generate_pdf(order: dict) -> bytes:
    """Une page par billet. `order` vient de db.load_order()."""
    pdf = FPDF()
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