"""The invoice record, and the checks its values must pass before any rule looks at them."""

import re
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict


def _number(v: str | None) -> str | None:
    if v is None:
        return None
    if not re.fullmatch(r"-?\d{1,12}(\.\d{1,6})?", v):
        raise ValueError("not a plain number such as 1234.50")
    return v


def _date(v: str | None) -> str | None:
    return None if v is None else date.fromisoformat(v).isoformat()


Number = Annotated[str | None, AfterValidator(_number)]
Day = Annotated[str | None, AfterValidator(_date)]


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Line(Strict):
    description: str
    quantity: Number
    unit_price: Number
    amount: Number
    vat_rate: Number


class Vat(Strict):
    rate: Number
    base: Number
    amount: Number


class Invoice(Strict):
    document_type: Literal["invoice", "credit_note", "other"]
    language: Literal["en", "fr", "other"]
    supplier_name: str | None
    supplier_vat_number: str | None
    supplier_iban: str | None
    invoice_number: str | None
    invoice_date: Day
    due_date: Day
    payment_terms: str | None
    currency: str | None
    lines: list[Line]
    vat: list[Vat]
    total_net: Number
    total_vat: Number
    total_gross: Number
    unreadable_fields: list[str]


def d(value: str | None) -> Decimal | None:
    return None if value is None else Decimal(value)


FIELDS = [
    "supplier_name", "supplier_vat_number", "supplier_iban", "invoice_number", "invoice_date", "due_date", "payment_terms", "currency",
    "total_net", "total_vat", "total_gross",
]  # fmt: skip


def schema() -> dict:
    """JSON schema for the model. Every field is required, so a missing value has to be an explicit null."""
    text, number = (
        {"type": "string"},
        {
            "type": ["string", "null"],
            "description": "Plain number with a dot, such as 1234.50. null if not on the document",
        },
    )
    maybe = lambda note: {"type": ["string", "null"], "description": note}  # noqa: E731

    def block(props):
        return {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}

    return block({
        "document_type": {"type": "string", "enum": ["invoice", "credit_note", "other"], "description": "other: anything that does not ask for payment of delivered goods or services, such as a quote, a delivery note, a statement or an advert"},
        "language": {"type": "string", "enum": ["en", "fr", "other"]},
        "supplier_name": maybe("The company that issued the document, not the customer"),
        "supplier_vat_number": maybe("VAT number of the supplier (TVA intracommunautaire)"),
        "supplier_iban": maybe("Bank account to pay to"),
        "invoice_number": maybe("Exactly as printed"),
        "invoice_date": maybe("YYYY-MM-DD"),
        "due_date": maybe("YYYY-MM-DD, only if printed or if the terms make it certain"),
        "payment_terms": maybe("As printed, short"),
        "currency": maybe("ISO code such as EUR"),
        "lines": {"type": "array", "items": block({"description": text, "quantity": number, "unit_price": number, "amount": number | {"description": "Line amount without VAT, as printed"}, "vat_rate": number | {"description": "Percent, such as 20 or 5.5"}})},
        "vat": {"type": "array", "description": "One entry per VAT rate, as printed in the VAT summary", "items": block({"rate": number, "base": number, "amount": number})},
        "total_net": number | {"description": "Total without VAT (Total HT), as printed"},
        "total_vat": number | {"description": "Total VAT (Total TVA), as printed"},
        "total_gross": number | {"description": "Total with VAT (Total TTC, amount due), as printed"},
        "unreadable_fields": {"type": "array", "items": text, "description": "Names of fields that are on the document but cannot be read with certainty"},
    })  # fmt: skip
