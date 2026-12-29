"""Measures how well the configured OCR and AI model read the test documents. Uses the real services and costs money (well under a dollar).

    python -m scripts.accuracy                 the 21 test documents
    python -m scripts.accuracy --set my-docs   your own folder: the files plus a truth.json in the same format

Writes docs/accuracy.md and tests/results/accuracy.json. Every value is compared with what is printed on the document.
"""

import argparse
import json
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from pathlib import Path

from invoices import settings as settings_module
from invoices.extract import ExtractionProblem, Extractor
from invoices.files import Unreadable, open_document
from invoices.model import FIELDS
from invoices.services import Ocr
from invoices.store import key_of

ROOT = Path(__file__).resolve().parents[1]
NUMBERS = {"total_net", "total_vat", "total_gross", "quantity", "unit_price", "amount", "vat_rate", "rate", "base"}


def same(field: str, printed, read) -> bool:
    if printed is None or read is None:
        return printed is read
    return Decimal(printed) == Decimal(read) if field in NUMBERS else key_of(printed) == key_of(read)


def table_same(field_names: list, printed: list, read: list) -> list[tuple[str, bool]]:
    """One result per printed cell. A missing or extra row counts as wrong cells."""
    out = []
    for i in range(max(len(printed), len(read))):
        for f in field_names:
            both = i < len(printed) and i < len(read)
            out.append((f, both and same(f, printed[i][f], read[i][f])))
    return out


def compare(printed: dict, read: dict) -> list[tuple[str, bool]]:
    out = [("document_type", printed["document_type"] == read["document_type"])]
    if printed["document_type"] == "other":
        return out
    out += [(f, same(f, printed[f], read[f])) for f in FIELDS]
    out += [
        (f"line {f}", ok)
        for f, ok in table_same(
            ["description", "quantity", "unit_price", "amount", "vat_rate"], printed["lines"], read["lines"]
        )
    ]
    order = lambda rows: sorted(rows, key=lambda v: Decimal(v["rate"] or 0))  # noqa: E731
    return out + [
        (f"VAT {f}", ok) for f, ok in table_same(["rate", "base", "amount"], order(printed["vat"]), order(read["vat"]))
    ]


def measure(settings, folder: Path) -> dict:
    truth = json.loads((folder / "truth.json").read_text())
    ocr, extractor = Ocr(settings), Extractor(settings)

    def one(name: str) -> dict:
        t = truth[name]
        try:
            doc = open_document((folder / name).read_bytes(), settings.config["rules"]["max_pages"])
            text = doc.text if len(doc.text) >= 40 else ocr.read(doc)
            invoice, used = extractor.read(doc, text)
        except Unreadable as e:
            return {"name": name, "type": t["type"], "note": f"not opened: {e}", "results": []}
        except ExtractionProblem as e:
            printed = t["printed"]
            return {
                "name": name,
                "type": t["type"],
                "note": str(e),
                "results": [(f, False) for f, _ in compare(printed, printed)],
            }
        read = invoice.model_dump()
        return {
            "name": name,
            "type": t["type"],
            "note": "",
            "used": used,
            "unsure": read["unreadable_fields"],
            "results": compare(t["printed"], read),
        }

    with ThreadPoolExecutor(4) as pool:
        return {
            "model": settings.config["model"],
            "ocr": settings.config["ocr"],
            "day": date.today().isoformat(),
            "documents": list(pool.map(one, truth)),
        }


def percent(results: list) -> str:
    return (
        f"{100 * sum(ok for _, ok in results) / len(results):.1f}% ({sum(ok for _, ok in results)}/{len(results)})"
        if results
        else "none"
    )


def report(run: dict) -> str:
    by_type, by_field = defaultdict(list), defaultdict(lambda: defaultdict(list))
    for d in run["documents"]:
        by_type[d["type"]] += d["results"]
        for f, ok in d["results"]:
            by_field[f][d["type"]].append((f, ok))
    types = [t for t, r in by_type.items() if r]
    out = [
        f"# Reading accuracy, {run['day']}",
        "",
        f"Model {run['model']}, OCR {run['ocr']}, {len(run['documents'])} documents. A field counts as right only if it equals what is printed.",
        "",
        "| Document type | Fields right |",
        "|---|---|",
    ]
    out += [f"| {t} | {percent(by_type[t])} |" for t in types]
    out += ["", "| Field | " + " | ".join(types) + " |", "|---|" + "---|" * len(types)]
    out += [f"| {f.replace('_', ' ')} | " + " | ".join(percent(by_field[f][t]) for t in types) + " |" for f in by_field]
    wrong = [
        (d["name"], sorted({f for f, ok in d["results"] if not ok}), d["note"])
        for d in run["documents"]
        if d["note"] or not all(ok for _, ok in d["results"])
    ]
    out += [
        "",
        "## Documents with a wrong or missing value",
        "",
        *[f"- {n}: {', '.join(f)}{' ' if f and note else ''}{note}" for n, f, note in wrong],
    ]
    return "\n".join(out) + "\n"


def main() -> None:
    args = argparse.ArgumentParser()
    args.add_argument("--set", type=Path, default=ROOT / "tests" / "set")
    folder = args.parse_args().set
    run = measure(settings_module.load(), folder)
    (ROOT / "tests" / "results" / "accuracy.json").write_text(json.dumps(run, indent=1, ensure_ascii=False) + "\n")
    (ROOT / "docs" / "accuracy.md").write_text(report(run))
    print(report(run))


if __name__ == "__main__":
    main()
