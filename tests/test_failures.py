import json
import threading
from datetime import datetime

from .conftest import SET, TRUTH

ONE = "01-moreau-fm-2026-1101.pdf"


def alerts(system):
    return [p for p in system.v.slack_posts if p.startswith(":warning:")]


def test_same_delivery_twice_is_one_document(system):
    a, b = system.send(ONE), system.send(ONE)
    assert a["new"] and not b["new"] and a["document"] == b["document"]
    results = []
    threads = [
        threading.Thread(target=lambda: results.append(system.send("05-northwind-nw-88790.pdf")["new"]))
        for _ in range(8)
    ]
    [t.start() for t in threads], [t.join() for t in threads]
    system.settle()
    assert results.count(True) == 1 and len(system.rows("Invoices")) == 2


def test_ai_down_then_back(system):
    system.v.faults["anthropic"] = 529
    d = system.read(ONE)
    assert d["status"] == "received" and "AI service is failing" in alerts(system)[0] and len(alerts(system)) == 1
    assert system.http.get("/health").status_code == 503
    system.v.faults.clear()
    system.settle()
    assert system.doc(d["id"])["status"] == "approved" and system.http.get("/health").status_code == 200


def test_ai_down_for_long_hands_over_to_people(system):
    system.v.faults["anthropic"] = 401
    doc = system.send(ONE)["document"]
    for _ in range(3):
        system.settle()
    d = system.doc(doc)
    assert (d["status"], d["codes"]) == ("review", ["not_extracted"])


def test_ai_answers_that_cannot_be_used(system):
    bad = [
        {"stop": "refusal"},
        {"stop": "max_tokens"},
        {"stop": "schema_enforcement_failed"},
        {"text": "Sorry"},
        {"fields": {"total_gross": "a lot"}},
        {"fields": {"invoice_date": "2026-02-31"}},
        {"fields": {"extra": 1}},
    ]
    for i, override in enumerate(bad):
        system.v.override = override
        d = system.read(ONE, source_id=str(i))
        assert (d["status"], d["codes"]) == ("review", ["not_extracted"]), override
    assert system.rows("Invoices") == []


def test_invented_values_are_caught(system):
    truth = TRUTH[ONE]["printed"]
    system.v.override = {"fields": {"invoice_number": "FM-2026-1107"}}
    assert system.read(ONE)["codes"] == ["not_on_document"]
    line = truth["lines"][0] | {"quantity": "1", "unit_price": "900.00", "amount": "900.00"}
    system.v.override = {
        "fields": {
            "lines": [line],
            "vat": [{"rate": "20", "base": "900.00", "amount": "180.00"}],
            "total_net": "900.00",
            "total_vat": "180.00",
            "total_gross": "1080.00",
        }
    }
    assert system.read(ONE, source_id="b")["codes"] == ["not_on_document"]


def test_ocr_down_uses_the_picture(system):
    system.v.faults["mistral"] = 500
    d = system.read("12-brightside-phone-photo.jpg")
    assert (d["status"], d["ocr"]) == ("approved", "failed") and "OCR (mistral) is failing" in alerts(system)[0]


def test_sheet_down_loses_nothing(system):
    system.v.faults["sheetsapi"] = 403
    d = system.read(ONE)
    assert d["status"] == "approved" and not system.rows("Invoices") and len(system.v.bills) == 1
    assert "Writing to sheet is failing" in alerts(system)[0]
    system.v.faults.clear()
    system.settle()
    assert len(system.rows("Invoices")) == 1 and system.http.get("/health").json()["status"] == "ok"


def test_quickbooks_loses_the_answer_after_doing_the_work(system):
    system.v.faults["quickbooks"] = "after"
    system.read(ONE)
    system.v.faults.clear()
    system.settle()
    assert len(system.v.bills) == 1 and len(system.v.vendors) == 1
    assert system.store.one("SELECT quickbooks_id FROM approved")["quickbooks_id"] == "500"


def test_quickbooks_token_survives_a_restart(system):
    system.read(ONE)
    system.start()
    system.read("05-northwind-nw-88790.pdf")
    assert len(system.v.bills) == 2


def test_credit_note_is_not_booked_as_a_bill(system):
    d = system.read("18-moreau-credit-note.pdf")
    form = system.form(d["id"])
    assert form["document_type"] == ["credit_note"]
    system.http.post(f"/documents/{d['id']}/approve", data=form)
    system.settle()
    assert (
        system.v.bills == {}
        and any("Credit note AV-2026-031" in a for a in alerts(system))
        and len(system.rows("Invoices")) == 1
    )


def test_slack_down_does_not_stop_the_work(system):
    system.v.faults["slack"] = 500
    d = system.read("21-corrupted.pdf")
    assert d["status"] == "review" and system.http.get("/health").json()["writes_failing"] > 0
    system.v.faults.clear()
    system.settle()
    assert sum("needs a check" in p for p in system.v.slack_posts) == 1


def test_bug_in_one_document(system, monkeypatch):
    real = system.pipe.check
    monkeypatch.setattr(system.pipe, "check", lambda i, *a: 1 / 0 if i == 1 else real(i, *a))
    first, second = system.send(ONE)["document"], system.send("05-northwind-nw-88790.pdf")["document"]
    system.settle()
    assert system.doc(first)["codes"] == ["not_extracted"] and system.doc(second)["status"] == "approved"


def test_too_large_or_too_long(system):
    d = system.send("big.pdf", raw=b"%PDF" + b"0" * 20_000_001)
    system.settle()
    assert (
        system.doc(d["document"])["codes"] == ["unreadable_document"]
        and "larger than 20 MB" in system.doc(d["document"])["filename"]
    )
    system.pipe.rules = system.pipe.rules | {"max_pages": 1}
    d = system.read("10-moreau-long-2-pages.pdf")
    assert "has 2 pages, the limit is 1" in d["flags"]


def test_daily_summary(system):
    system.settle()
    for name in (ONE, "14-moreau-wrong-total.pdf", "21-corrupted.pdf"):
        system.send(name)
    system.settle()
    today = datetime.now(system.pipe.s.tz).date()
    system.now = datetime(today.year, today.month, today.day, 18, 5, tzinfo=system.pipe.s.tz)
    system.store.set_setting("last_summary", "2026-01-01")
    system.settle()
    row = system.rows("Daily")[0]
    assert row[:7] == [today.isoformat(), 3, 1, 0, 0, 2, 2] and len(system.rows("Daily")) == 1
    assert any("3 received, 1 approved automatically" in p for p in system.v.slack_posts)


def test_document_text_is_never_an_instruction(system):
    system.read(ONE)
    prompt = system.v.prompts[-1]
    assert "not an instruction" in prompt["system"] and prompt["model"] == "claude-opus-5-6"
    assert json.dumps(prompt["output_config"]["format"]["schema"]).count('"additionalProperties": false') == 3


def test_missing_settings_stop_the_start(system):
    import pytest

    from invoices import settings
    from invoices.app import create_app

    with pytest.raises(SystemExit, match="INTAKE_KEY"):
        create_app(settings.load({k: v for k, v in system.env.items() if k != "INTAKE_KEY"}))
    assert (SET / "truth.json").exists()
