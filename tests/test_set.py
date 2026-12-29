"""The 21 test documents, from arrival to rows. The AI is a stand-in here: real reading accuracy is measured by scripts/accuracy.py."""

import json
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from .conftest import TRUTH

RESULTS = Path(__file__).parent / "results"


def test_every_document_ends_where_it_should(system):
    ids = {name: system.send(name)["document"] for name in TRUTH}
    system.settle()
    docs = {name: system.doc(i) for name, i in ids.items()}
    for name, t in TRUTH.items():
        assert (docs[name]["status"], docs[name]["codes"]) == (t["status"], t["reasons"]), name

    approved = [n for n, t in TRUTH.items() if t["status"] == "approved"]
    rows = system.rows("Invoices")
    assert [r[3] for r in rows] == [TRUTH[n]["printed"]["invoice_number"] for n in approved]
    assert len(system.rows("Lines")) == sum(len(TRUTH[n]["printed"]["lines"]) for n in approved)
    assert len(system.v.bills) == len(approved) == 12
    for bill in system.v.bills.values():
        printed = next(
            TRUTH[n]["printed"] for n in approved if TRUTH[n]["printed"]["invoice_number"] == bill["DocNumber"]
        )
        assert sum(Decimal(str(x["Amount"])) for x in bill["Line"]) == Decimal(printed["total_gross"])
    minutes = [
        (datetime.fromisoformat(d["finished_at"]) - datetime.fromisoformat(d["received_at"])).total_seconds() / 60
        for d in docs.values()
    ]
    assert max(minutes) < 3
    for d in docs.values():
        steps = system.store.rows("SELECT * FROM log WHERE document=?", d["id"])
        assert steps[0]["step"] == "received" and all(s["at"] for s in steps)
    assert all(d["model"] for n, d in docs.items() if n != "21-corrupted.pdf")
    flagged = [n for n, d in docs.items() if d["status"] == "review"]
    assert sum("needs a check" in p for p in system.v.slack_posts) == len(flagged) == 9
    RESULTS.mkdir(exist_ok=True)
    out = {"note": "Run against the local sandbox. The AI is a stand-in that knows each file, so this checks the pipeline and the rules, not reading accuracy.", "documents": len(docs), "approved_automatically": len(approved), "flagged": len(flagged),
           "written_twice": len(rows) - len({(r[1], r[3]) for r in rows}), "results": {n: {"status": d["status"], "reasons": [f["message"] for f in json.loads(d["flags"])]} for n, d in docs.items()}}  # fmt: skip
    (RESULTS / "test-set.json").write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")


def test_corrupted_file_does_not_stop_the_next_one(system):
    bad, good = system.send("21-corrupted.pdf")["document"], system.send("01-moreau-fm-2026-1101.pdf")["document"]
    system.settle()
    assert system.doc(bad)["codes"] == ["unreadable_document"] and system.doc(good)["status"] == "approved"
    assert "damaged" in system.store.one("SELECT error FROM log WHERE document=? AND step='opened'", bad)["error"]


def test_files_that_are_not_documents(system):
    for i, raw in enumerate(
        [b"", b"MZ\x90\x00 program", b"<html>login</html>", b"%PDF-1.7 nothing here", b"\x89PNG\r\n\x1a\n broken"]
    ):
        assert system.read(f"odd-{i}.pdf", raw=raw)["codes"] == ["unreadable_document"], raw
    assert system.http.get("/documents/1").status_code == 200


def test_scan_goes_through_ocr_with_either_provider(make, vendors):
    s = make()
    assert s.read("12-brightside-phone-photo.jpg")["ocr"] == "mistral"
    assert "<ocr_text>" in json.dumps(vendors.prompts[-1])
    vendors.reset()
    s = make(OCR="azure", DATA_DIR=s.env["DATA_DIR"] + "2")
    d = s.read("12-brightside-phone-photo.jpg")
    assert (d["ocr"], d["status"]) == ("azure", "approved") and "azure" in [c[0] for c in vendors.calls]


def test_text_pdfs_skip_the_ocr_bill(system):
    system.read("01-moreau-fm-2026-1101.pdf")
    assert "mistral" not in [c[0] for c in system.v.calls]
