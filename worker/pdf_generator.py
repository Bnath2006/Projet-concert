from decimal import Decimal
from zoneinfo import ZoneInfo

import segno
from fpdf import FPDF
from fpdf.fonts import FontFace

from ticket_code import ticket_code

PARIS = ZoneInfo("Europe/Paris")

ENCODING = "cp1252"   # latin-1 + les caractères œ, ’, —, €...

# Couleurs du site (frontend/styles.css)
INK = (32, 33, 29)
MUTED = (119, 120, 111)
LINE = (222, 221, 213)
PAPER = (246, 245, 240)
ORANGE = (232, 92, 61)

MARGIN = 20
CARD_PADDING = 10
QR_SIZE = 35


def _safe(text) -> str:
    """Hors cp1252 (emoji, cyrillique...), les polices de base affichent '?'."""
    return str(text).encode(ENCODING, "replace").decode(ENCODING)


def _price(amount) -> str:
    return f"{Decimal(str(amount)):.2f} €".replace(".", ",")


class TicketPDF(FPDF):
    """Bandeau en haut et numéro de page en bas de chaque page."""

    def __init__(self, order_id):
        super().__init__()
        self.order_id = order_id
        self.core_fonts_encoding = ENCODING
        self.set_margins(MARGIN, 36, MARGIN)
        self.set_auto_page_break(True, margin=25)
        self.set_title(_safe(f"Billets - commande n° {order_id}"))

    def header(self):
        self.set_fill_color(*INK)
        self.rect(0, 0, self.w, 24, style="F")
        self.set_fill_color(*ORANGE)
        self.rect(0, 24, self.w, 1.5, style="F")
        self.set_xy(MARGIN, 7)
        self.set_text_color(255, 255, 255)
        self.set_font("Helvetica", "B", 16)
        self.cell(self.epw / 2, 10, "encore")
        self.set_font("Helvetica", size=10)
        self.cell(self.epw / 2, 10, _safe(f"Commande n° {self.order_id}"), align="R")
        self.set_text_color(*INK)
        self.set_xy(MARGIN, self.t_margin)

    def footer(self):
        self.set_y(-15)
        self.set_font("Helvetica", size=9)
        self.set_text_color(*MUTED)
        self.cell(0, 6, f"Page {self.page_no()} / {{nb}}", align="C")

    def text_block(self, text, size, height, style="", color=INK, x=MARGIN, width=0):
        """Texte aligné à gauche, renvoyé à la ligne s'il est trop long."""
        self.set_x(x)
        self.set_font("Helvetica", style, size)
        self.set_text_color(*color)
        self.multi_cell(
            width, height, _safe(text), align="L", new_x="LMARGIN", new_y="NEXT"
        )


def _draw_qr(pdf: TicketPDF, content: str, x: float, y: float) -> None:
    """Dessine le QR code en carrés noirs, nets à toute taille d'impression."""
    matrix = segno.make_qr(content, error="m").matrix
    module = QR_SIZE / len(matrix)
    pdf.set_fill_color(0, 0, 0)
    for row, cells in enumerate(matrix):
        start = None
        # Les carrés voisins sont réunis : pas de fin trait blanc entre eux.
        for column, dark in enumerate((*cells, 0)):
            if dark and start is None:
                start = column
            elif not dark and start is not None:
                pdf.rect(
                    x + start * module,
                    y + row * module,
                    (column - start) * module,
                    module,
                    style="F",
                )
                start = None


def _summary_page(pdf: TicketPDF, order: dict) -> None:
    lines = order["lines"]
    total_tickets = sum(line["quantity"] for line in lines)
    total_price = sum(
        (Decimal(str(line["unit_price"])) * line["quantity"] for line in lines),
        Decimal("0"),
    )

    pdf.add_page()
    pdf.text_block("Récapitulatif de la commande", 20, 10, "B")
    pdf.text_block(f"Nombre de billets : {total_tickets}", 11, 8, color=MUTED)
    pdf.ln(6)

    pdf.set_font("Helvetica", size=10)
    pdf.set_text_color(*INK)
    pdf.set_draw_color(*LINE)
    with pdf.table(
        col_widths=(86, 16, 32, 36),
        text_align=("LEFT", "CENTER", "RIGHT", "RIGHT"),
        borders_layout="HORIZONTAL_LINES",
        headings_style=FontFace(emphasis="BOLD", color=INK, fill_color=PAPER),
        line_height=6,
        padding=2,
    ) as table:
        table.row(_safe(title) for title in ("Billet", "Qté", "Prix unitaire", "Sous-total"))
        for line in lines:
            date = line["event_date"].astimezone(PARIS)
            subtotal = Decimal(str(line["unit_price"])) * line["quantity"]
            table.row([
                _safe(
                    f"{line['event_name']} — {line['ticket_name']}\n"
                    f"{date:%d/%m/%Y} à {date:%H:%M}\n"
                    f"{line['location'] or '-'}"
                ),
                str(line["quantity"]),
                _safe(_price(line["unit_price"])),
                _safe(_price(subtotal)),
            ])

    pdf.ln(6)
    pdf.set_font("Helvetica", "B", 14)
    pdf.cell(0, 10, _safe(f"Montant total : {_price(total_price)}"), align="R")


def _ticket_page(pdf: TicketPDF, order_id, line: dict, number: int) -> None:
    date = line["event_date"].astimezone(PARIS)
    x = MARGIN + CARD_PADDING
    width = pdf.epw - 2 * CARD_PADDING

    pdf.add_page()
    top = pdf.get_y()
    pdf.set_y(top + CARD_PADDING)
    pdf.text_block(f"{line['ticket_name']} ({number}/{line['quantity']})", 11, 6, "B", ORANGE, x, width)
    pdf.ln(2)
    # Textes très longs en plus petit, pour que le billet tienne sur une page.
    title_size, title_height = (24, 11) if len(line["event_name"]) <= 80 else (12, 6)
    pdf.text_block(line["event_name"], title_size, title_height, "B", INK, x, width)
    pdf.ln(6)

    row = pdf.get_y()
    columns = (
        ("DATE", f"{date:%d/%m/%Y}"),
        ("HEURE", f"{date:%H:%M}"),
        ("PRIX", _price(line["unit_price"])),
    )
    for index, (label, value) in enumerate(columns):
        column = x + index * width / 3
        pdf.set_y(row)
        pdf.text_block(label, 9, 5, color=MUTED, x=column, width=width / 3)
        pdf.text_block(value, 14, 8, "B", x=column, width=width / 3)

    pdf.ln(5)
    pdf.text_block("LIEU", 9, 5, color=MUTED, x=x, width=width)
    location = line["location"] or "-"
    location_size, location_height = (14, 8) if len(location) <= 80 else (10, 5)
    pdf.text_block(location, location_size, location_height, "B", x=x, width=width)
    pdf.ln(7)

    # Talon détachable
    pdf.set_draw_color(*MUTED)
    pdf.set_dash_pattern(dash=2, gap=2)
    pdf.line(MARGIN, pdf.get_y(), pdf.w - MARGIN, pdf.get_y())
    pdf.set_dash_pattern()
    pdf.ln(6)
    ticket_number = f"{order_id}-{line['line_id']}-{number}"
    stub = pdf.get_y()
    pdf.text_block("BILLET N°", 9, 5, color=MUTED, x=x, width=width - QR_SIZE)
    pdf.text_block(ticket_number, 18, 9, "B", x=x, width=width - QR_SIZE)
    pdf.ln(3)
    pdf.text_block("QR code à présenter à l'entrée,\nimprimé ou sur téléphone", 9, 5, color=MUTED, x=x, width=width - QR_SIZE)
    _draw_qr(pdf, ticket_code(ticket_number), x + width - QR_SIZE, stub)
    pdf.set_y(stub + QR_SIZE)

    # Le cadre est tracé à la fin : sa hauteur dépend de la longueur des textes.
    pdf.set_draw_color(*LINE)
    pdf.rect(MARGIN, top, pdf.epw, pdf.get_y() + CARD_PADDING - top)
    pdf.set_fill_color(*ORANGE)
    pdf.rect(MARGIN, top, 2, pdf.get_y() + CARD_PADDING - top, style="F")


def generate_pdf(order: dict) -> bytes:
    """Une page récapitulative, puis une page par billet."""
    pdf = TicketPDF(order["id"])
    _summary_page(pdf, order)
    for line in order["lines"]:
        for number in range(1, line["quantity"] + 1):
            _ticket_page(pdf, order["id"], line, number)
    return bytes(pdf.output())
