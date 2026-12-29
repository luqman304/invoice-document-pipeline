import json

from fastapi.testclient import TestClient

from .conftest import TRUTH


def approve(system, doc_id, **changes):
    form = system.form(doc_id) | {k: v if isinstance(v, list) else [v] for k, v in changes.items()}
    return system.http.post(f"/documents/{doc_id}/approve", data=form)


def test_page_shows_document_fields_and_exact_reason(system):
    d = system.read("14-moreau-wrong-total.pdf")
    page = system.http.get(f"/documents/{d['id']}").text
    assert (
        "Net 144.80 plus VAT 28.96 is 173.76, but the total says 183.76." in page
        and "name=total_gross value='183.76' class=look" in page
    )
    assert system.http.get(f"/documents/{d['id']}/pages/0").content.startswith(b"\x89PNG")
    assert system.http.get(f"/documents/{d['id']}/pages/9").status_code == 404
    assert "wrong-total" in system.http.get("/").text


def test_correct_and_approve_writes_and_logs_the_change(system):
    d = system.read("14-moreau-wrong-total.pdf")
    assert approve(system, d["id"], total_gross="173,76", seconds="42.5").status_code == 303
    system.settle()
    done = system.doc(d["id"])
    assert (done["status"], done["decided_by"], done["review_seconds"], done["data"]["total_gross"]) == (
        "approved",
        "marie",
        42.5,
        "173.76",
    )
    change = system.store.rows("SELECT field, before, after FROM corrections")
    assert change == [{"field": "total_gross", "before": '"183.76"', "after": '"173.76"'}]
    assert system.rows("Invoices")[0][9] == 173.76 and len(system.v.bills) == 1
    assert "Gross total" in system.http.get("/report").text


def test_one_click_approval_changes_nothing(system):
    d = system.read("16-garnier-above-limit.pdf")
    assert approve(system, d["id"]).status_code == 303
    assert system.store.rows("SELECT * FROM corrections") == [] and system.doc(d["id"])["data"] == d["data"]


def test_duplicate_cannot_be_written_even_by_a_person(system):
    system.read("04-northwind-nw-88213.pdf")
    d = system.read("13-northwind-nw-88213-copy.pdf")
    assert d["codes"] == ["duplicate_number"]
    r = approve(system, d["id"])
    assert r.status_code == 409 and "cannot be written twice" in r.text
    r = approve(system, d["id"], invoice_number="nw 88213")
    assert r.status_code == 409
    system.http.post(f"/documents/{d['id']}/reject", data={"token": system.form(d["id"])["token"], "reason": "copy"})
    system.settle()
    assert system.doc(d["id"])["status"] == "rejected" and len(system.rows("Invoices")) == len(system.v.bills) == 1


def test_two_copies_waiting_for_review_are_noticed(system):
    first = system.read("15-delta-unknown-supplier.pdf")
    second = system.read("15-delta-unknown-supplier.pdf", source_id="again")
    assert first["codes"] == ["unknown_supplier"] and second["codes"] == ["unknown_supplier", "duplicate_number"]


def test_new_supplier(system):
    d = system.read("15-delta-unknown-supplier.pdf")
    assert "not in the list" in approve(system, d["id"]).text
    assert approve(system, d["id"], add_supplier="1").status_code == 303
    assert "Delta Signs SAS" in system.http.get("/suppliers").text
    system.settle()
    assert "Delta Signs SAS" in system.v.vendors


def test_impostor_with_a_known_name(system):
    system.v.override = {"fields": {"supplier_vat_number": "FR00000000000"}}
    d = system.read("01-moreau-fm-2026-1101.pdf")
    assert "unknown_supplier" in d["codes"]
    r = approve(system, d["id"], add_supplier="1")
    assert r.status_code == 409 and "already in the list with VAT number" in r.text


def test_bad_input_keeps_what_was_typed(system):
    d = system.read("14-moreau-wrong-total.pdf")
    r = approve(system, d["id"], invoice_date="next week", payment_terms="typed by hand")
    assert r.status_code == 422 and "correct invoice date" in r.text and "typed by hand" in r.text
    r = approve(system, d["id"], invoice_number="")
    assert r.status_code == 409 and "Fill in first: invoice number" in r.text
    assert system.doc(d["id"])["status"] == "review"


def test_document_typed_in_by_hand(system):
    d = system.read("21-corrupted.pdf")
    printed = TRUTH["03-moreau-fm-2026-1203.pdf"]["printed"]
    line, vat = printed["lines"][0], printed["vat"][0]
    form = (
        {k: [v] for k, v in printed.items() if isinstance(v, str)}
        | {f"line_{k}": [v] for k, v in line.items()}
        | {f"vat_{k}": [v] for k, v in vat.items()}
    )
    assert approve(system, d["id"], **form).status_code == 303
    system.settle()
    assert system.rows("Lines")[0][5] == line["description"]


def test_second_click_and_two_reviewers(system):
    d = system.read("16-garnier-above-limit.pdf")
    form = system.form(d["id"])
    codes = [system.http.post(f"/documents/{d['id']}/approve", data=form).status_code for _ in range(2)]
    system.settle()
    assert codes == [303, 200] and len(system.v.bills) == 1


def test_login_and_forged_forms(system):
    d = system.read("16-garnier-above-limit.pdf")
    form = system.form(d["id"])
    assert system.http.post(f"/documents/{d['id']}/approve", data=form | {"token": ["0"]}).status_code == 403
    system.http.auth = ("marie", "wrong")
    for path in (
        "/",
        "/documents",
        "/suppliers",
        "/report",
        f"/documents/{d['id']}",
        f"/documents/{d['id']}/original",
        f"/documents/{d['id']}/pages/0",
        "/export/invoices.csv",
    ):
        assert system.http.get(path).status_code == 401, path
    assert system.http.post(f"/documents/{d['id']}/approve", data=form).status_code == 401
    assert system.send("01-moreau-fm-2026-1101.pdf", key="wrong")["http"] == 401


def test_text_from_a_supplier_cannot_run(system):
    evil = '=HYPERLINK("http://evil")<script>alert(1)</script>\''
    line = TRUTH["14-moreau-wrong-total.pdf"]["printed"]["lines"][0] | {"description": evil}
    system.v.override = {"fields": {"lines": [line], "payment_terms": evil}}
    d = system.read("14-moreau-wrong-total.pdf")
    page = system.http.get(f"/documents/{d['id']}").text
    assert "<script>alert" not in page
    assert approve(system, d["id"]).status_code == 303
    assert "'=HYPERLINK" in system.http.get("/export/lines.csv").text


def test_upload_exports_and_report(system):
    token = system.form(system.read("16-garnier-above-limit.pdf")["id"])["token"][0]
    from .conftest import SET

    r = system.http.post(
        "/upload", data={"token": token}, files={"file": ("a.pdf", (SET / "01-moreau-fm-2026-1101.pdf").read_bytes())}
    )
    assert r.status_code == 303
    system.settle()
    text = system.http.get("/export/invoices.csv").text
    assert "FM-2026-1101" in text and "126.96" in text
    bc = system.http.get("/documents/2/business-central.json").json()
    assert (
        bc["vendorNumber"] == "V-1001"
        and bc["vendorInvoiceNumber"] == "FM-2026-1101"
        and bc["purchaseInvoiceLines"][0]["unitCost"] == 4.9
    )
    assert system.http.get("/documents/1/business-central.json").status_code == 404
    assert "Above limit" in system.http.get("/report").text and system.http.get("/documents").status_code == 200


def test_supplier_page_changes_the_account(system):
    d = system.read("17-northwind-new-bank-account.pdf")
    assert d["codes"] == ["bank_details_changed"]
    token, x = (
        system.form(d["id"])["token"][0],
        system.store.one("SELECT * FROM suppliers WHERE name LIKE 'Northwind%'"),
    )
    system.http.post(
        f"/suppliers/{x['id']}",
        data={
            "token": token,
            "vat_number": x["vat_number"],
            "iban": "GB00 TEST 0000 0000 0099 99",
            "account_id": "99",
            "bc_vendor": "V-1",
        },
    )
    again = system.read("17-northwind-new-bank-account.pdf", source_id="again")
    assert again["codes"] == ["duplicate_number"] and json.loads(
        system.store.one("SELECT aliases FROM suppliers WHERE id=?", x["id"])["aliases"]
    )


def test_sign_in_page(system):
    d = system.read("16-garnier-above-limit.pdf")
    c = TestClient(system.app, base_url="https://invoices.example", follow_redirects=False)
    page = c.get(f"/documents/{d['id']}")
    assert page.status_code == 401 and "Password" in page.text and "Garnier" not in page.text and "www-authenticate" not in page.headers
    enter = lambda **k: c.post("/sign-in", data={"name": "Marie", "password": "sandbox-admin", "to": f"/documents/{d['id']}"} | k)  # noqa: E731
    assert enter(password="no").status_code == 401 and enter(name=" ").status_code == 401 and "staff" not in c.cookies
    assert enter(to="//evil.example").headers["location"] == "/" and enter(to="https://evil.example").headers["location"] == "/"
    r = enter()
    assert r.headers["location"] == f"/documents/{d['id']}" and all(x in r.headers["set-cookie"] for x in ("HttpOnly", "Secure", "SameSite=lax"))
    assert "Garnier" in c.get(r.headers["location"]).text and "Marie" in c.get("/").text
    good = c.cookies["staff"]
    c.cookies.set("staff", good[:-1] + ("0" if good[-1] != "0" else "1"), domain="invoices.example")
    assert c.get("/").status_code == 401


def test_ten_wrong_passwords_lock_the_address(system):
    c = TestClient(system.app, base_url="https://invoices.example", follow_redirects=False)
    enter = lambda p: c.post("/sign-in", data={"name": "x", "password": p}).status_code  # noqa: E731
    assert [enter(f"guess {i}") for i in range(10)] == [401] * 10
    assert enter("sandbox-admin") == 429 and c.get("/", auth=("x", "sandbox-admin")).status_code == 401
