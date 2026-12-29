"""Validation rules. Each one has its own reason, so the reviewer knows exactly what to look at."""

import re
from datetime import date, timedelta
from decimal import Decimal

from .model import Invoice, d
from .store import key_of

REQUIRED = ["supplier_name", "invoice_number", "invoice_date", "currency", "total_net", "total_vat", "total_gross"]


def flag(code: str, message: str, field: str = "") -> dict:
    return {"code": code, "message": message, "field": field}


def label(name: str) -> str:
    return name.replace("_", " ").capitalize()


def number_forms(value: str) -> list[str]:
    """How an amount may be printed, with separators removed: 1234.5 may appear as 1 234,50 or 1234.50."""
    amount = f"{abs(Decimal(value)):.2f}"
    return [amount.replace(".", ""), amount.split(".")[0]] if amount.endswith(".00") else [amount.replace(".", "")]


def seen_in(text: str, invoice: Invoice) -> list[dict]:
    """Guards against invented values: what the model reports must really appear in the text of the document."""
    if len(text) < 40:
        return []
    flat, digits = key_of(text), [re.sub(r"\D", "", n) for n in re.findall(r"\d[\d\s.,\u00a0\u202f'’]*", text)]
    out = []
    if invoice.invoice_number and key_of(invoice.invoice_number) not in flat:
        out.append(
            flag(
                "not_on_document",
                f"Invoice number {invoice.invoice_number} was not found in the text of the document.",
                "invoice_number",
            )
        )
    if invoice.total_gross and not any(any(f in x for x in digits) for f in number_forms(invoice.total_gross)):
        out.append(
            flag(
                "not_on_document",
                f"Total {invoice.total_gross} was not found in the text of the document.",
                "total_gross",
            )
        )
    return out


def check(
    invoice: Invoice, *, rules: dict, supplier: dict | None, today: date, duplicate_of: int | None, text: str = ""
) -> list[dict]:
    if invoice.document_type == "other":
        return [flag("not_an_invoice", "This does not look like an invoice.")]
    out = []
    tolerance = Decimal(rules["rounding_tolerance"])
    if invoice.document_type == "credit_note":
        out.append(flag("credit_note", "This is a credit note. Credit notes are always checked by a person."))
    for name in invoice.unreadable_fields:
        out.append(flag("unreadable_field", f"{label(name)} cannot be read with certainty.", name))
    for name in REQUIRED:
        if not getattr(invoice, name) and name not in invoice.unreadable_fields:
            out.append(flag("unreadable_field", f"{label(name)} is missing or cannot be read.", name))

    net, vat, gross = d(invoice.total_net), d(invoice.total_vat), d(invoice.total_gross)
    if None not in (net, vat, gross) and abs(net + vat - gross) > tolerance:
        out.append(
            flag(
                "total_mismatch", f"Net {net} plus VAT {vat} is {net + vat}, but the total says {gross}.", "total_gross"
            )
        )
    if not invoice.lines:
        out.append(flag("unreadable_field", "No line items were found.", "lines"))
    amounts = [d(x.amount) for x in invoice.lines]
    if any(a is None for a in amounts):
        out.append(flag("unreadable_field", "A line amount cannot be read.", "lines"))
    elif amounts and net is not None and abs(sum(amounts) - net) > tolerance:
        out.append(
            flag("total_mismatch", f"The lines add up to {sum(amounts)}, but the net total says {net}.", "total_net")
        )
    for i, line in enumerate(invoice.lines, 1):
        q, p, a = d(line.quantity), d(line.unit_price), d(line.amount)
        if None not in (q, p, a) and abs(q * p - a) > tolerance:
            out.append(
                flag(
                    "line_mismatch",
                    f"Line {i}: {q} x {p} is {(q * p).quantize(Decimal('0.01'))}, but the line says {a}. There may be a discount.",
                    "lines",
                )
            )

    known_rates = {Decimal(r) for r in rules["vat_rates"]}
    for v in invoice.vat:
        rate, base, amount = d(v.rate), d(v.base), d(v.amount)
        if rate is not None and rate not in known_rates:
            out.append(flag("vat_mismatch", f"VAT rate {rate}% is not one of the expected rates.", "vat"))
        if None not in (rate, base, amount) and abs(base * rate / 100 - amount) > max(
            tolerance, Decimal("0.01") * len(invoice.lines)
        ):
            out.append(
                flag(
                    "vat_mismatch",
                    f"{rate}% of {base} is {(base * rate / 100).quantize(Decimal('0.01'))}, but the VAT line says {amount}.",
                    "vat",
                )
            )
    if invoice.vat and vat is not None and all(v.amount for v in invoice.vat):
        total = sum(d(v.amount) for v in invoice.vat)
        if abs(total - vat) > tolerance:
            out.append(flag("vat_mismatch", f"The VAT lines add up to {total}, but total VAT says {vat}.", "total_vat"))
    if not invoice.vat and vat:
        out.append(
            flag("vat_mismatch", f"Total VAT is {vat}, but there is no VAT breakdown to check it against.", "vat")
        )

    if invoice.supplier_name and not supplier:
        out.append(flag("unknown_supplier", f"{invoice.supplier_name} is not in the supplier list.", "supplier_name"))
    if supplier and supplier["iban"] and invoice.supplier_iban and key_of(invoice.supplier_iban) != supplier["iban"]:
        out.append(
            flag(
                "bank_details_changed",
                "The bank account is not the one on file for this supplier. Call them on a known number before paying.",
                "supplier_iban",
            )
        )
    if duplicate_of:
        out.append(
            flag(
                "duplicate_number",
                f"Invoice {invoice.invoice_number} from this supplier was already received (document {duplicate_of}).",
                "invoice_number",
            )
        )

    if invoice.invoice_date:
        issued = date.fromisoformat(invoice.invoice_date)
        if issued > today:
            out.append(flag("date_problem", f"The invoice date {issued} is in the future.", "invoice_date"))
        elif issued < today - timedelta(days=rules["max_age_days"]):
            out.append(
                flag(
                    "date_problem",
                    f"The invoice date {issued} is more than {rules['max_age_days']} days ago.",
                    "invoice_date",
                )
            )
        if invoice.due_date and date.fromisoformat(invoice.due_date) < issued:
            out.append(flag("date_problem", "The due date is before the invoice date.", "due_date"))
    if invoice.currency and invoice.currency not in rules["currencies"]:
        out.append(flag("currency", f"{invoice.currency} is not one of the usual currencies.", "currency"))
    if gross is not None and gross > Decimal(rules["auto_approve_limit"]):
        out.append(
            flag(
                "above_limit",
                f"The total is above {rules['auto_approve_limit']}, so a person has to approve it.",
                "total_gross",
            )
        )
    if gross is not None and gross <= 0 and invoice.document_type == "invoice":
        out.append(flag("total_mismatch", "The total is zero or negative.", "total_gross"))
    return out + seen_in(text, invoice)
