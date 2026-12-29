"""The clean rows, in each format an accountant may want."""

import csv
import io
from decimal import Decimal

from .model import Invoice, d

INVOICE_COLUMNS = [
    "Document",
    "Supplier",
    "Supplier VAT number",
    "Invoice number",
    "Invoice date",
    "Due date",
    "Currency",
    "Net",
    "VAT",
    "Gross",
    "Payment terms",
    "Approved by",
    "Original",
    "Sample data",
]
LINE_COLUMNS = [
    "Document",
    "Supplier",
    "Invoice number",
    "Invoice date",
    "Line",
    "Description",
    "Quantity",
    "Unit price",
    "Net amount",
    "VAT rate",
    "Account",
    "Currency",
]
DAY_COLUMNS = [
    "Day",
    "Received",
    "Approved automatically",
    "Approved by a person",
    "Rejected",
    "Flagged",
    "Waiting for review",
    "Average minutes, received to finished",
    "Average review minutes",
    "Sample data",
]


def num(value: str | None):
    """Sheets gets real numbers. Two decimals are exact enough for a float at these sizes."""
    return "" if value is None else float(value)


def invoice_row(doc: dict, inv: Invoice, supplier: dict, sample: bool, link: str) -> list:
    return [doc["id"], supplier["name"], inv.supplier_vat_number or "", inv.invoice_number, inv.invoice_date, inv.due_date or "", inv.currency, num(inv.total_net), num(inv.total_vat),
            num(inv.total_gross), inv.payment_terms or "", doc["decided_by"], link, "yes" if sample else ""]  # fmt: skip


def line_rows(doc: dict, inv: Invoice, supplier: dict, account: str) -> list[list]:
    return [[doc["id"], supplier["name"], inv.invoice_number, inv.invoice_date, i, x.description, num(x.quantity), num(x.unit_price), num(x.amount), num(x.vat_rate), account, inv.currency]
            for i, x in enumerate(inv.lines, 1)]  # fmt: skip


def to_csv(columns: list[str], rows: list[list]) -> str:
    def safe(v):  # a supplier controls this text, and Excel would run it if it looked like a formula
        return "'" + v if isinstance(v, str) and v[:1] in "=+-@\t\r" and v else v

    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(columns)
    writer.writerows([safe(v) for v in row] for row in rows)
    return "\ufeff" + out.getvalue()  # the mark makes Excel show accents correctly


def quickbooks_bill(inv: Invoice, supplier: dict, config: dict) -> dict:
    """VAT goes to its own account as a line, which works in every QuickBooks region, so the bill total equals the invoice total."""
    account = supplier["account_id"] or config["expense_account_id"]

    def line(amount: Decimal, description: str, account_id: str) -> dict:
        return {
            "DetailType": "AccountBasedExpenseLineDetail",
            "Amount": float(amount),
            "Description": description[:4000],
            "AccountBasedExpenseLineDetail": {"AccountRef": {"value": account_id}},
        }

    lines = [line(d(x.amount), x.description, account) for x in inv.lines if x.amount]
    rest = d(inv.total_net) - sum((d(x.amount) for x in inv.lines if x.amount), Decimal(0))
    if rest:  # a person approved it although the lines and the net total differ
        lines.append(line(rest, "Difference between lines and net total", account))
    for v in inv.vat:
        if d(v.amount):
            lines.append(line(d(v.amount), f"VAT {v.rate}%", config["vat_account_id"]))
    vat_rest = d(inv.total_gross) - d(inv.total_net) - sum((d(v.amount) for v in inv.vat if v.amount), Decimal(0))
    if vat_rest:
        lines.append(line(vat_rest, "VAT not in the breakdown", config["vat_account_id"]))
    bill = {
        "DocNumber": inv.invoice_number[:21],
        "TxnDate": inv.invoice_date,
        "Line": lines,
        "PrivateNote": f"Supplier invoice {inv.invoice_number}",
    }
    if inv.due_date:
        bill["DueDate"] = inv.due_date
    if config["multicurrency"]:
        bill["CurrencyRef"] = {"value": inv.currency}
    return bill


def business_central(inv: Invoice, supplier: dict, account: str) -> dict:
    """The same invoice as a Dynamics 365 Business Central API v2.0 request. Field by field in docs/business-central-mapping.md."""
    return {
        "vendorNumber": supplier["bc_vendor"],
        "vendorInvoiceNumber": inv.invoice_number[:35],
        "invoiceDate": inv.invoice_date,
        "postingDate": inv.invoice_date,
        **({"dueDate": inv.due_date} if inv.due_date else {}),
        **({"currencyCode": inv.currency} if inv.currency != "EUR" else {}),
        "purchaseInvoiceLines": [
            {
                "lineType": "Account",
                "lineObjectNumber": account,
                "description": x.description[:100],
                "quantity": float(x.quantity) if x.quantity and x.unit_price else 1,
                "unitCost": float(x.unit_price) if x.quantity and x.unit_price else num(x.amount),
                **({"taxCode": f"VAT{x.vat_rate}"} if x.vat_rate else {}),
            }
            for x in inv.lines
        ],
    }
