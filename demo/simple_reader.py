"""Reads typed PDF invoices with plain rules. The public demo uses it when no paid AI is connected.

It understands common French and English layouts only, and no scans or photos. What it misses stays empty, and the checks send the document to a person.
"""

import re

import pypdfium2 as pdfium

from invoices.files import PDFIUM

MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec janv févr mars avr mai juin juil août sept oct nov déc".split()
AMOUNT = r"-?\d{1,3}(?:[ .,\u00a0\u202f]\d{3})*[.,]\d{2}|-?\d+[.,]\d{2}"
DAY = r"\d{1,2}[/.-]\d{1,2}[/.-]\d{4}|\d{4}-\d{2}-\d{2}|\d{1,2}(?:er)? [A-Za-zéûÉ]+\.? \d{4}"
LINE = re.compile(rf"^(?P<text>.*[^\W\d_].*?)\s+(?P<qty>\d+(?:[.,]\d+)?)\s+(?P<price>{AMOUNT})\s*[€$£]?\s+(?:(?P<vat>\d+(?:[.,]\d+)?)\s*%\s+)?(?P<amount>{AMOUNT})\s*[€$£]?$")
FIELDS = "supplier_name supplier_vat_number supplier_iban invoice_number invoice_date due_date payment_terms currency total_net total_vat total_gross".split()

MUST = ["supplier_name", "invoice_number", "invoice_date", "total_net", "total_gross"]


def text_of(file: bytes) -> str:
    if not file.startswith(b"%PDF"):
        return ""
    with PDFIUM:
        pdf = pdfium.PdfDocument(file)
        try:
            return "\n".join(page.get_textpage().get_text_range() for page in pdf).replace("\r", "")
        finally:
            pdf.close()


def number(text: str | None) -> str | None:
    if not text:
        return None
    digits = re.sub(r"[ \u00a0\u202f]", "", text)
    if "," in digits and "." in digits:
        digits = digits.replace("," if digits.rfind(".") > digits.rfind(",") else ".", "")
    return digits.replace(",", ".")


def day(text: str | None) -> str | None:
    if not text:
        return None
    if m := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", text):
        return text
    if m := re.fullmatch(r"(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})", text):
        d, month, y = m.groups()
    else:
        d, name, y = re.fullmatch(r"(\d{1,2})(?:er)? (\S+?)\.? (\d{4})", text).groups()
        found = [i for i, short in enumerate(MONTHS) if name.lower().startswith(short)]
        if not found:
            return None
        month = found[-1] % 12 + 1
    return f"{y}-{int(month):02}-{int(d):02}"


def after(words: str, wanted: str, text: str) -> str | None:
    m = re.search(rf"(?:{words})[^\n]*?({wanted})", text, re.I | re.M)
    return m[1].strip() if m else None


def read(file: bytes) -> dict:
    text = text_of(file)
    if len(text) < 40:  # a scan or a photo
        return {"document_type": "invoice", "language": "other", **dict.fromkeys(FIELDS), "lines": [], "vat": [], "unreadable_fields": MUST}
    low = text.lower()
    rows = [m for m in map(LINE.match, text.split("\n")) if m and not re.match(r"(sub)?-?total|tva|vat|net|montant", m["text"], re.I)]
    kind = "other" if "pas une facture" in low or not re.search(r"invoice|facture|avoir|credit note", low) else "credit_note" if re.search(r"^avoir\b|credit note", low, re.M) else "invoice"
    head = [x.strip() for x in text.split("\n") if x.strip()]
    title = re.compile(r"(?:tax )?invoice\b|facture\b|avoir\b|credit note|page \d|n°|date|bon de livraison|delivery note", re.I)
    names = [x for x in head[:4] if not title.match(x) and re.search(r"[^\W\d_]{3}", x)]
    name = names[0] if names else None
    if name and len(names) > 1 and re.match(r"[^\d,]+$", names[1]) and len(name.split()) == 1:  # a name printed on two lines
        name = f"{name} {names[1]}"
    accounts = [re.sub(r"\s", "", m[0]) for m in re.finditer(r"\b[A-Z]{2}\d{2}(?:[ \n]?[A-Z0-9]{4}){2,7}(?:[ \n]?\d{1,3})?\b", text)]
    vats = re.findall(rf"(?:tva|vat)\s+(\d+(?:[.,]\d+)?)\s*%[^\d\n]*({AMOUNT})\D+({AMOUNT})", text, re.I)
    out = {
        "document_type": kind, "language": "fr" if re.search(r"facture|échéance|avoir", low) else "en",
        "supplier_name": name.title() if name and name.isupper() else name,
        "supplier_vat_number": after("tva|vat", r"\b[A-Z]{2}[A-Z0-9]{8,12}\b", re.sub(r"(?<=\d) (?=\d)", "", text)),
        "supplier_iban": next((x for x in accounts if len(x) >= 15), None),
        "invoice_number": after(r"invoice (?:no|number|n°|#)\.?|facture(?: n°)?|n°(?! ?tva)|numéro", r"(?<![\w/.-])(?=[\w/-]*\d)[A-Z][\w/-]{2,}\b|\b\d{4,}\b", text),
        "invoice_date": day(after(r"^date|issued|invoice date|date d'émission|^du", DAY, text) or after(r"\bdate\b", DAY, text)) if re.search(DAY, text) else None,
        "due_date": day(after(r"échéance|due|payable (?:before|by)|à régler avant", DAY, text)),
        "payment_terms": after(r"^", r"paiement à (?:\d+ jours|réception)|net \d+ days|due on receipt", text),
        "currency": "EUR" if re.search(r"€|\beur\b", low) else "GBP" if "£" in low else "USD" if "$" in low else None,
        "lines": [{"description": m["text"], "quantity": number(m["qty"]), "unit_price": number(m["price"]), "amount": number(m["amount"]), "vat_rate": number(m["vat"])} for m in rows],
        "vat": [{"rate": number(r), "base": number(b), "amount": number(a)} for r, b, a in vats],
        "total_net": number(after(r"total ht|net total|sub-?total|total net", AMOUNT, text)),
        "total_vat": number(after(r"total tva|total vat|montant tva", AMOUNT, text)),
        "total_gross": number(after(r"total ttc|total due|amount due|net à payer|grand total|total à payer", AMOUNT, text)),
    }  # fmt: skip
    # Its own misses are named, so that the checks show them to a person.
    out["unreadable_fields"] = [f for f in MUST if not out[f]] if kind != "other" else []
    return out
