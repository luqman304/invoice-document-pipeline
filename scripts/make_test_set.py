"""Draws the test documents in tests/set and writes what is printed on each one to tests/set/truth.json.

All companies, numbers and bank accounts are invented. Run: python -m scripts.make_test_set
"""

import io
import json
import random
from decimal import Decimal
from pathlib import Path

import pypdfium2 as pdfium
from PIL import Image, ImageFilter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

OUT = Path(__file__).resolve().parents[1] / "tests" / "set"
W, H = A4
D = Decimal
CUSTOMER = ["Atelier Lumen", "12 rue des Exemples", "75000 Paris", "France"]
SUPPLIERS = {
    "moreau": dict(name="Papeterie Moreau SARL", address="4 place du Modèle, 69000 Lyon", vat="FR11222333444", iban="FR7600000000000000000000001", lang="fr", terms="Paiement à 30 jours"),
    "northwind": dict(name="Northwind Hosting Ltd", address="1 Sample Street, London", vat="GB111222333", iban="GB00TEST00000000000001", lang="en", terms="Net 14 days"),
    "garnier": dict(name="Électricité Garnier", address="8 avenue Fictive, 31000 Toulouse", vat="FR22333444555", iban="FR7600000000000000000000002", lang="fr", terms="Paiement à réception"),
    "brightside": dict(name="Brightside Cleaning", address="22 Example Quay, Dublin", vat="IE1234567X", iban="IE00TEST00000000000003", lang="en", terms="Net 30 days"),
    "delta": dict(name="Delta Signs SAS", address="3 rue Inventée, 59000 Lille", vat="FR99888777666", iban="FR7600000000000000000000009", lang="fr", terms="Paiement à 30 jours"),
}  # fmt: skip


def money(x: Decimal, lang: str) -> str:
    s = f"{x:,.2f}"
    return s.replace(",", " ").replace(".", ",") if lang == "fr" else s


def day(iso: str, lang: str) -> str:
    y, m, d = iso.split("-")
    months = "January February March April May June July August September October November December".split()
    return f"{d}/{m}/{y}" if lang == "fr" else f"{int(d)} {months[int(m) - 1]} {y}"


def build(
    supplier: str, number: str, issued: str, due: str, lines: list, *, kind="invoice", wrong_total=None, iban=None
) -> dict:
    s = SUPPLIERS[supplier]
    items = [
        dict(description=t, quantity=D(q), unit_price=D(p), amount=(D(q) * D(p)).quantize(D("0.01")), vat_rate=D(r))
        for t, q, p, r in lines
    ]
    vat = []
    for rate in sorted({i["vat_rate"] for i in items}):
        base = sum(i["amount"] for i in items if i["vat_rate"] == rate)
        vat.append(dict(rate=rate, base=base, amount=(base * rate / 100).quantize(D("0.01"))))
    net, tax = sum(i["amount"] for i in items), sum(v["amount"] for v in vat)
    return dict(document_type=kind, language=s["lang"], supplier_name=s["name"], supplier_vat_number=s["vat"], supplier_iban=iban or s["iban"], invoice_number=number, invoice_date=issued, due_date=due,
                payment_terms=s["terms"], currency="EUR", lines=items, vat=vat, total_net=net, total_vat=tax, total_gross=D(wrong_total) if wrong_total else net + tax, unreadable_fields=[])  # fmt: skip


def classic(c, t, s, note):
    """French layout: header left, ruled table, totals at the bottom right."""
    c.setFont("Helvetica-Bold", 16), c.drawString(50, H - 60, t["supplier_name"])
    (
        c.setFont("Helvetica", 9),
        c.drawString(50, H - 76, s["address"]),
        c.drawString(50, H - 88, f"N° TVA : {t['supplier_vat_number']}"),
    )
    (
        c.setFont("Helvetica-Bold", 20),
        c.drawRightString(W - 50, H - 60, "AVOIR" if t["document_type"] == "credit_note" else "FACTURE"),
    )
    c.setFont("Helvetica", 10)
    for i, x in enumerate(
        [
            f"N° {t['invoice_number']}",
            f"Date : {day(t['invoice_date'], 'fr')}",
            f"Échéance : {day(t['due_date'], 'fr')}",
        ]
    ):
        c.drawRightString(W - 50, H - 80 - 14 * i, x)
    for i, x in enumerate(["Facturé à :", *CUSTOMER]):
        c.drawString(330, H - 140 - 13 * i, x)
    table(c, t, H - 230, ["Désignation", "Qté", "P.U. HT", "TVA", "Montant HT"], "fr", grid=True)
    c.setFont("Helvetica", 9), c.drawString(50, 90, f"{t['payment_terms']}. IBAN : {spaced(t['supplier_iban'])}")
    c.drawString(50, 60, note or "Document d'exemple. Société fictive.")


def modern(c, t, s, note):
    """English layout: coloured side panel, light table."""
    c.setFillColor(colors.HexColor("#17324d")), c.rect(0, 0, 165, H, fill=1, stroke=0), c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 13)
    for i, x in enumerate(t["supplier_name"].split(" ", 1)):
        c.drawString(20, H - 60 - 16 * i, x)
    c.setFont("Helvetica", 8)
    side = [
        s["address"].split(",")[0],
        s["address"].split(", ")[1],
        f"VAT {t['supplier_vat_number']}",
        "",
        "Pay to",
        spaced(t["supplier_iban"])[:24],
        spaced(t["supplier_iban"])[24:].strip(),
        "",
        "Terms",
        t["payment_terms"],
    ]
    for i, x in enumerate(side):
        c.drawString(20, H - 105 - 12 * i, x)
    (
        c.setFillColor(colors.black),
        c.setFont("Helvetica", 26),
        c.drawString(190, H - 64, "Credit note" if t["document_type"] == "credit_note" else "Invoice"),
    )
    c.setFont("Helvetica", 10)
    for i, (k, v) in enumerate(
        [
            ("Invoice no.", t["invoice_number"]),
            ("Issued", day(t["invoice_date"], "en")),
            ("Due", day(t["due_date"], "en")),
            ("Billed to", ", ".join(CUSTOMER)),
        ]
    ):
        c.drawString(190, H - 100 - 15 * i, k), c.drawString(260, H - 100 - 15 * i, v)
    table(c, t, H - 200, ["Item", "Qty", "Price", "VAT", "Amount"], "en", x0=190)
    c.setFont("Helvetica", 8), c.drawString(190, 40, note or "Sample document. Fictional company.")


def boxed(c, t, s, note):
    """Tradesman's layout: centred header, boxed details, totals in a box on the left."""
    c.setFont("Times-Bold", 22), c.drawCentredString(W / 2, H - 60, t["supplier_name"].upper())
    (
        c.setFont("Times-Roman", 10),
        c.drawCentredString(W / 2, H - 76, f"{s['address']} - TVA intracom. {t['supplier_vat_number']}"),
    )
    c.rect(50, H - 160, 230, 62), c.rect(300, H - 160, W - 350, 62)
    (
        c.setFont("Times-Bold", 11),
        c.drawString(58, H - 114, f"Facture {t['invoice_number']}"),
        c.setFont("Times-Roman", 10),
    )
    (
        c.drawString(58, H - 130, f"du {day(t['invoice_date'], 'fr')}"),
        c.drawString(58, H - 146, f"à régler avant le {day(t['due_date'], 'fr')}"),
    )
    for i, x in enumerate(CUSTOMER[:3]):
        c.drawString(308, H - 114 - 15 * i, x)
    table(c, t, H - 195, ["Travaux", "Qté", "Prix unit.", "TVA", "Total HT"], "fr", grid=True, left_totals=True)
    (
        c.setFont("Times-Italic", 9),
        c.drawCentredString(W / 2, 70, f"{t['payment_terms']} sur le compte {spaced(t['supplier_iban'])}"),
    )
    c.drawCentredString(W / 2, 50, note or "Document d'exemple. Société fictive.")


def spaced(iban: str) -> str:
    return " ".join(iban[i : i + 4] for i in range(0, len(iban), 4))


def table(c, t, y, heads, lang, x0=50, grid=False, left_totals=False):
    wide = W - 50 - x0
    xs = [x0, x0 + wide * 0.55, x0 + wide * 0.71, x0 + wide * 0.81, x0 + wide]

    def header(y):
        c.setFont("Helvetica-Bold", 9), c.drawString(xs[0] + 4, y, heads[0])
        for x, h in zip(xs[1:], heads[1:], strict=True):
            c.drawRightString(x - 4, y, h)
        c.line(x0, y - 5, W - 50, y - 5), c.setFont("Helvetica", 9)

    header(y)
    for i in t["lines"]:
        y -= 18
        if y < 190:
            c.drawRightString(W - 50, 40, "page suivante" if lang == "fr" else "continued"), c.showPage()
            y = H - 80
            header(y)
            y -= 18
        c.drawString(xs[0] + 4, y, i["description"])
        for x, v in zip(
            xs[1:],
            [
                f"{i['quantity']:g}".replace(".", "," if lang == "fr" else "."),
                money(i["unit_price"], lang),
                f"{i['vat_rate']:g} %".replace(".", "," if lang == "fr" else "."),
                money(i["amount"], lang),
            ],
            strict=True,
        ):
            c.drawRightString(x - 4, y, v)
        if grid:
            c.setStrokeColor(colors.lightgrey), c.line(x0, y - 5, W - 50, y - 5), c.setStrokeColor(colors.black)
    y -= 34
    words = (
        ("Total HT", "TVA {r} % sur {b}", "Total TVA", "Total TTC")
        if lang == "fr"
        else ("Net total", "VAT {r}% on {b}", "Total VAT", "Total due")
    )
    rows = (
        [(words[0], t["total_net"])]
        + [
            (
                words[1].format(
                    r=f"{v['rate']:g}".replace(".", "," if lang == "fr" else "."), b=money(v["base"], lang)
                ),
                v["amount"],
            )
            for v in t["vat"]
        ]
        + [(words[2], t["total_vat"]), (words[3], t["total_gross"])]
    )
    right = 330 if left_totals else W - 54
    if left_totals:
        c.rect(50, y - 15 * len(rows) + 4, 290, 15 * len(rows) + 12)
    for i, (k, v) in enumerate(rows):
        c.setFont("Helvetica-Bold" if i == len(rows) - 1 else "Helvetica", 10)
        (
            c.drawRightString(right - 96, y - 15 * i, k),
            c.drawRightString(right, y - 15 * i, money(v, lang) + (" €" if lang == "fr" else " EUR")),
        )


def draw(t: dict, layout, supplier: str, note: str = "") -> bytes:
    out = io.BytesIO()
    c = canvas.Canvas(out, pagesize=A4, invariant=1)
    layout(c, t, SUPPLIERS[supplier], note)
    c.save()
    return out.getvalue()


def picture(pdf: bytes, scale: float) -> Image.Image:
    return pdfium.PdfDocument(pdf)[0].render(scale=scale).to_pil().convert("RGB")


def blurry_scan(pdf: bytes) -> bytes:
    """A poor office scan: grey, low resolution, soft, slightly turned, speckled, and with no text layer."""
    img = picture(pdf, 1.35).convert("L").rotate(1.1, fillcolor=246, expand=False).filter(ImageFilter.GaussianBlur(0.9))
    dots, rnd = img.load(), random.Random(7)
    for _ in range(9000):
        dots[rnd.randrange(img.width), rnd.randrange(img.height)] = rnd.randrange(90, 230)
    jpeg, out = io.BytesIO(), io.BytesIO()
    img.save(jpeg, "JPEG", quality=38)
    c = canvas.Canvas(out, pagesize=A4, invariant=1)
    c.drawImage(ImageReader(io.BytesIO(jpeg.getvalue())), 0, 0, W, H)
    c.save()
    return out.getvalue()


def phone_photo(pdf: bytes) -> bytes:
    img = picture(pdf, 2.0)
    w, h = img.size
    img = img.transform(
        (w, h),
        Image.Transform.QUAD,
        (-30, -60, 20, h + 50, w + 70, h + 20, w + 30, -20),
        Image.Resampling.BICUBIC,
        fillcolor=(120, 96, 72),
    )
    out = io.BytesIO()
    img.save(out, "JPEG", quality=80)
    return out.getvalue()


def delivery_note() -> bytes:
    out = io.BytesIO()
    c = canvas.Canvas(out, pagesize=A4, invariant=1)
    c.setFont("Helvetica-Bold", 20), c.drawString(50, H - 70, "BON DE LIVRAISON"), c.setFont("Helvetica", 11)
    for i, x in enumerate(
        [
            "Papeterie Moreau SARL",
            "Livraison BL-7781 du 09/12/2026",
            "Livré à : Atelier Lumen",
            "",
            "12 x Ramettes A4",
            "3 x Classeurs",
            "",
            "Reçu en bon état. Signature :",
            "",
            "Ce document n'est pas une facture.",
        ]
    ):
        c.drawString(50, H - 110 - 18 * i, x)
    c.save()
    return out.getvalue()


def documents():
    """name, type of document, bytes, truth, expected status, expected reasons"""
    m, n, g, b = "moreau", "northwind", "garnier", "brightside"
    clean = [
        ("01-moreau-fm-2026-1101.pdf", m, classic, build(m, "FM-2026-1101", "2026-11-03", "2026-12-03", [("Ramettes papier A4 80 g", "12", "4.90", "20"), ("Classeurs à levier", "20", "2.35", "20")])),
        ("02-moreau-fm-2026-1148.pdf", m, classic, build(m, "FM-2026-1148", "2026-11-17", "2026-12-17", [("Cartouches d'encre noire", "3", "38.50", "20"), ("Guide pratique (livre)", "2", "18.00", "5.5")])),
        ("03-moreau-fm-2026-1203.pdf", m, classic, build(m, "FM-2026-1203", "2026-12-02", "2027-01-01", [("Enveloppes C5, boîte de 500", "4", "21.75", "20")])),
        ("04-northwind-nw-88213.pdf", n, modern, build(n, "NW-88213", "2026-11-01", "2026-11-15", [("Managed server, November", "1", "249.00", "20"), ("Extra backup space, 200 GB", "2", "12.50", "20")])),
        ("05-northwind-nw-88790.pdf", n, modern, build(n, "NW-88790", "2026-12-01", "2026-12-15", [("Managed server, December", "1", "249.00", "20"), ("Extra backup space, 200 GB", "2", "12.50", "20"), ("Domain renewal", "3", "14.20", "20")])),
        ("06-northwind-nw-88791.pdf", n, modern, build(n, "NW-88791", "2026-12-01", "2026-12-15", [("Support hours", "2.5", "85.00", "20")])),
        ("07-garnier-g2026-341.pdf", g, boxed, build(g, "G2026/341", "2026-11-20", "2026-11-20", [("Dépannage tableau électrique", "1.5", "64.00", "10"), ("Disjoncteur 20 A", "2", "14.80", "10")])),
        ("08-garnier-g2026-366.pdf", g, boxed, build(g, "G2026/366", "2026-12-08", "2026-12-08", [("Installation de prises", "6", "42.00", "10"), ("Luminaires LED pour l'atelier", "8", "159.90", "20"), ("Déplacement", "1", "35.00", "10")])),
        ("09-brightside-b-5520.pdf", b, modern, build(b, "B-5520", "2026-11-30", "2026-12-30", [("Office cleaning, November", "4", "95.00", "0")])),
        ("10-moreau-long-2-pages.pdf", m, classic, build(m, "FM-2026-1210", "2026-12-04", "2027-01-03", [(f"Fourniture de bureau réf. {1000 + i}", str(1 + i % 4), f"{3 + i * 0.35:.2f}", "20") for i in range(32)])),
    ]  # fmt: skip
    for name, s, layout, truth in clean:
        yield name, "clean PDF", draw(truth, layout, s), truth, "approved", []

    t = build(
        g,
        "G2026/352",
        "2026-11-27",
        "2026-11-27",
        [("Remplacement de l'interrupteur différentiel", "1", "128.40", "10"), ("Main-d'œuvre", "2", "64.00", "10")],
    )
    yield "11-garnier-blurry-scan.pdf", "blurry scan", blurry_scan(draw(t, boxed, g)), t, "review", ["unreadable_field"]
    t = build(
        b,
        "B-5533",
        "2026-12-07",
        "2027-01-06",
        [("Window cleaning", "1", "140.00", "0"), ("Office cleaning, first week of December", "1", "95.00", "0")],
    )
    yield "12-brightside-phone-photo.jpg", "photo", phone_photo(draw(t, modern, b)), t, "approved", []
    yield (
        "13-northwind-nw-88213-copy.pdf",
        "problem",
        draw(clean[3][3], modern, n, "COPY. Sample document. Fictional company."),
        clean[3][3],
        "review",
        ["duplicate_number"],
    )
    t = build(
        m,
        "FM-2026-1217",
        "2026-12-09",
        "2027-01-08",
        [("Agendas 2027", "10", "11.20", "20"), ("Stylos, boîte de 50", "2", "16.40", "20")],
        wrong_total="183.76",
    )
    yield "14-moreau-wrong-total.pdf", "problem", draw(t, classic, m), t, "review", ["total_mismatch"]
    t = build("delta", "DS-0098", "2026-12-10", "2027-01-09", [("Enseigne lumineuse, acompte", "1", "480.00", "20")])
    yield "15-delta-unknown-supplier.pdf", "problem", draw(t, classic, "delta"), t, "review", ["unknown_supplier"]
    t = build(g, "G2026/370", "2026-12-14", "2026-12-14", [("Mise aux normes de l'atelier", "1", "6850.00", "20")])
    yield "16-garnier-above-limit.pdf", "problem", draw(t, boxed, g), t, "review", ["above_limit"]
    t = build(
        n,
        "NW-88902",
        "2026-12-15",
        "2026-12-29",
        [("Migration work", "4", "85.00", "20")],
        iban="GB00TEST00000000009999",
    )
    yield "17-northwind-new-bank-account.pdf", "problem", draw(t, modern, n), t, "review", ["bank_details_changed"]
    t = build(
        m,
        "AV-2026-031",
        "2026-12-11",
        "2026-12-11",
        [("Retour de classeurs à levier", "5", "2.35", "20")],
        kind="credit_note",
    )
    yield "18-moreau-credit-note.pdf", "problem", draw(t, classic, m), t, "review", ["credit_note"]
    t = build(
        b, "B-5541", "2026-12-14", "2027-01-13", [("Office cleaning, second week of December", "1", "95.00", "0")]
    )
    yield "19-brightside-b-5541.pdf", "clean PDF", draw(t, modern, b), t, "approved", []
    empty = dict.fromkeys(
        [
            "supplier_vat_number",
            "supplier_iban",
            "invoice_number",
            "invoice_date",
            "due_date",
            "payment_terms",
            "currency",
            "total_net",
            "total_vat",
            "total_gross",
        ]
    )
    other = (
        dict(
            document_type="other",
            language="fr",
            supplier_name="Papeterie Moreau SARL",
            lines=[],
            vat=[],
            unreadable_fields=[],
        )
        | empty
    )
    yield "20-moreau-delivery-note.pdf", "not an invoice", delivery_note(), other, "review", ["not_an_invoice"]
    yield (
        "21-corrupted.pdf",
        "damaged file",
        draw(clean[2][3], classic, m)[:900],
        None,
        "review",
        ["unreadable_document"],
    )


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    truth = {}
    for name, kind, data, record, status, reasons in documents():
        (OUT / name).write_bytes(data)
        truth[name] = {"type": kind, "status": status, "reasons": reasons, "printed": record}
    text = json.dumps(
        truth,
        indent=1,
        ensure_ascii=False,
        default=lambda x: f"{x.normalize():f}" if x == x.to_integral() and x.as_tuple().exponent > -2 else f"{x:f}",
    )
    (OUT / "truth.json").write_text(text + "\n")
    print(f"{len(truth)} documents in {OUT}")


if __name__ == "__main__":
    main()
