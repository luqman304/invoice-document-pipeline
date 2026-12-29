"""Web server: receives files, and gives staff the review queue, the record of every document and the exports."""

import hashlib
import hmac
import json
import re
import secrets
import threading
from contextlib import asynccontextmanager
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import ValidationError

from . import export
from . import settings as settings_module
from .files import Unreadable, page_image
from .look import Look, e, figures, table, tag
from .model import Invoice
from .pipeline import MAX_BYTES, CannotApprove, Pipeline
from .store import Store, key_of

SCRIPT = """let seen=0,last=performance.now();const tick=()=>{const n=performance.now();if(!document.hidden)seen+=n-last;last=n};document.addEventListener('visibilitychange',()=>{const n=performance.now();if(document.hidden)seen+=n-last;last=n});
document.querySelectorAll('form').forEach(f=>f.addEventListener('submit',()=>{tick();const s=f.querySelector('[name=seconds]');if(s)s.value=(seen/1000).toFixed(1)}));
document.querySelectorAll('[data-add]').forEach(b=>b.addEventListener('click',()=>{const t=document.getElementById(b.dataset.add),r=t.rows[t.rows.length-1].cloneNode(true);r.querySelectorAll('input').forEach(i=>i.value='');t.appendChild(r);r.querySelector('input').focus()}))"""

LABELS = {
    "supplier_name": "Supplier", "supplier_vat_number": "Supplier VAT number", "invoice_number": "Invoice number", "invoice_date": "Invoice date (YYYY-MM-DD)", "due_date": "Due date (YYYY-MM-DD)",
    "payment_terms": "Payment terms", "currency": "Currency", "supplier_iban": "Bank account (IBAN)", "total_net": "Net total (HT)", "total_vat": "VAT total (TVA)", "total_gross": "Gross total (TTC)",
}  # fmt: skip
LINE = ["description", "quantity", "unit_price", "amount", "vat_rate"]
VAT = ["rate", "base", "amount"]
NUMBERS = {"total_net", "total_vat", "total_gross", "quantity", "unit_price", "amount", "vat_rate", "rate", "base"}
STATUS = {"received": ("Being read", ""), "review": ("Needs a check", "warn"), "approved": ("Approved", "good"), "rejected": ("Rejected", "bad")}


def typed_number(text: str) -> str:
    """People type 1 234,50 as well as 1,234.50. The last separator is the decimal one."""
    t = re.sub(r"[\s\u00a0\u202f'’€$£%]", "", text)
    if "," in t and "." in t:
        t = t.replace("," if t.rfind(".") > t.rfind(",") else ".", "")
    return t.replace(",", ".")


def from_form(form, before: dict) -> Invoice:
    def value(name: str, raw: str):
        raw = raw.strip()
        return (typed_number(raw) if name in NUMBERS else raw) or None

    def table(prefix: str, names: list[str]) -> list[dict]:
        columns = [form.getlist(f"{prefix}_{n}") for n in names]
        rows = [{n: value(n, v) for n, v in zip(names, row, strict=True)} for row in zip(*columns, strict=True)]
        return [r for r in rows if any(r.values())]

    lines = [r | {"description": r["description"] or ""} for r in table("line", LINE)]
    data = {f: value(f, form.get(f, "")) for f in LABELS} | {"lines": lines, "vat": table("vat", VAT)}
    data["currency"] = data["currency"] and data["currency"].upper()
    return Invoice.model_validate(
        data
        | {
            "document_type": form.get("document_type"),
            "language": before.get("language", "other"),
            "unreadable_fields": [],
        }
    )


def create_app(settings=None, clock=None, background: bool = True) -> FastAPI:
    s = settings or settings_module.load()
    if s.missing():
        raise SystemExit("Not set yet: " + ", ".join(s.missing()))
    store = Store(s.data_dir, s.suppliers)
    pipe = Pipeline(s, store, **({"clock": clock} if clock else {}))

    @asynccontextmanager
    async def lifespan(_):
        if background:
            threading.Thread(target=pipe.loop, daemon=True).start()
        yield
        pipe.stop.set()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.store, app.state.pipe = store, pipe
    look = app.state.look = Look(app, s.config["business"]["name"], s.get("ADMIN_PASSWORD"), s.get("PUBLIC_URL").startswith("https"), s.get("SAMPLE_NOTE", "Sample data. The companies and invoices are fictional.") if s.config["sample_data"] else "")
    staff = look.staff
    form_token = hmac.new(s.get("ADMIN_PASSWORD").encode(), b"forms", hashlib.sha256).hexdigest()
    hidden = f"<input type=hidden name=token value={form_token}>"

    async def our_form(request: Request):
        form = await request.form()
        if not secrets.compare_digest(str(form.get("token", "")).encode(), form_token.encode()):
            raise HTTPException(403, "this form is out of date, reload the page")
        return form

    def find(doc_id: int) -> dict:
        doc = store.one("SELECT * FROM documents WHERE id=?", doc_id)
        if not doc:
            raise HTTPException(404)
        return doc

    def page(title: str, body: str, status: int = 200, at: str = "", done: str = "") -> HTMLResponse:
        waiting = store.one("SELECT COUNT(*) c FROM documents WHERE status='review'")["c"]
        links = [("/", f"To check ({waiting})"), ("/documents", "All documents"), ("/suppliers", "Suppliers"), ("/report", "Report")]
        return look.page(title, body, links, status, at, f"<p class='note good' role=status>{e(done)}</p>" if done else "", SCRIPT)

    def money(amount, currency: str = "") -> str:
        try:
            return f"{Decimal(str(amount)):,.2f} {e(currency)}".strip()
        except (InvalidOperation, ValueError):
            return e(amount)

    def local(at: str, form: str = "%d %b %Y, %H:%M") -> str:
        return datetime.fromisoformat(at).astimezone(s.tz).strftime(form).lstrip("0") if at else ""

    def listing(rows: list[dict], status: bool, empty: str = "Nothing here yet.") -> str:
        out = []
        for x in rows:
            data = json.loads(x["data"] or "{}")
            reasons = "<br>".join(e(f["message"]) for f in json.loads(x["flags"])) or e(x["reject_reason"])
            by = f"<br><span class='quiet small'>{'automatically' if x['decided_by'] == 'automatic' else 'by ' + e(x['decided_by'])}</span>" if x["decided_by"] else ""
            row = [f"<a href='/documents/{x['id']}'>{e(x['filename'])}</a>", e(data.get("supplier_name")), e(data.get("invoice_number")), money(data["total_gross"], data.get("currency") or "") if data.get("total_gross") else ""]
            out.append(row + ([tag(*STATUS[x["status"]]) + by] if status else []) + [reasons if not status or x["status"] in ("review", "rejected") else ""])
        return table(["Document", "Supplier", "Number", "#Total"] + (["Status"] if status else []) + ["Reason"], out, empty)

    # ---- intake ----
    @app.post("/intake")
    async def intake(
        request: Request,
        file: UploadFile = File(),
        source: str = Form(max_length=40),
        source_id: str = Form(max_length=300),
        filename: str = Form("", max_length=300),
        link: str = Form("", max_length=1000),
    ):
        if not secrets.compare_digest(request.headers.get("x-intake-key", "").encode(), s.get("INTAKE_KEY").encode()):
            raise HTTPException(401, "wrong key")
        raw = await file.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raw = b""  # keep a record and tell a person, rather than refuse the same file every minute
            filename = f"(larger than 20 MB) {filename or file.filename}"
        safe_link = link if link.startswith("https://") else ""
        return await run_in_threadpool(pipe.receive, source, source_id, filename or file.filename or "", raw, safe_link)

    @app.get("/health")
    def health():
        state = pipe.health()
        return JSONResponse(state, 200 if state["status"] == "ok" else 503)

    # ---- review ----
    @app.get("/", dependencies=[Depends(staff)])
    def queue(done: str = ""):
        rows = store.rows("SELECT * FROM documents WHERE status='review' ORDER BY id")
        upload = f"<form method=post action=/upload enctype=multipart/form-data class='card row'>{hidden}<label>Add a document by hand<input type=file name=file accept='.pdf,image/*' required></label><button>Add</button></form>"
        intro = "<p class=quiet>The checks found something in these documents. All others were approved automatically.</p>" if rows else ""
        return page("Invoices to check", intro + listing(rows, False, "Nothing is waiting. New documents that need a person appear here.") + upload, done={"approved": "Approved. The invoice is being written to the sheet and to QuickBooks.", "rejected": "Rejected. Nothing was written."}.get(done, ""))

    @app.post("/upload")
    async def upload(form=Depends(our_form), who: str = Depends(staff)):
        file = form.get("file")
        raw = await file.read(MAX_BYTES + 1) if hasattr(file, "read") else b""
        if not raw or len(raw) > MAX_BYTES:
            raise HTTPException(422, "choose a file of at most 20 MB")
        await run_in_threadpool(pipe.receive, "upload", secrets.token_hex(12), file.filename or "", raw)
        return RedirectResponse("/documents", 303)

    @app.get("/documents", dependencies=[Depends(staff)])
    def documents():
        links = "<div class=go><a class=button href='/export/invoices.csv'>Invoices as CSV</a><a class=button href='/export/lines.csv'>Lines as CSV</a></div>"
        return page("All documents", links + listing(store.rows("SELECT * FROM documents ORDER BY id DESC LIMIT 300"), True))

    def editor(doc: dict, data: dict, said: str = "") -> str:
        flags = json.loads(doc["flags"])
        look = {f["field"] for f in flags}
        reasons = "".join(f"<li>{e(f['message'])}</li>" for f in flags)
        mark = lambda name: " class=look" if name in look else ""  # noqa: E731
        fields = "".join(
            f"<label>{label}<input name={name} value='{e(data.get(name))}'{mark(name)}></label>"
            for name, label in LABELS.items()
        )
        kinds = "".join(
            f"<option value={k}{' selected' if data.get('document_type') == k else ''}>{label}</option>"
            for k, label in [("invoice", "Invoice"), ("credit_note", "Credit note"), ("other", "Something else")]
        )

        def rows(prefix, names, items):
            def cells(item):
                return "".join(f"<td><input name={prefix}_{n} aria-label='{n.replace('_', ' ')}' value='{e(item.get(n))}'>" for n in names)

            return "".join(f"<tr>{cells(i)}</tr>" for i in [*items, {}])

        known = store.find_supplier(data.get("supplier_name") or "", data.get("supplier_vat_number") or "")
        add = "" if known else "<label class=check><input type=checkbox name=add_supplier value=1>Add this supplier to the list</label>"
        return (
            (f"<p class='note bad' role=alert>{e(said)}</p>" if said else "")
            + (f"<div class='note warn'><b>Why a person has to look</b><ul>{reasons}</ul></div>" if flags else "")
            + f"<form method=post action=/documents/{doc['id']}/approve class=card>{hidden}<input type=hidden name=seconds value=0>"
            f"<div class=fields><label>Document type<select name=document_type>{kinds}</select></label>{fields}</div>"
            f"<h2>Lines</h2><div class=rows><table{mark('lines')}><thead><tr><th style='width:44%'>Description<th>Quantity<th>Unit price<th>Net amount<th>VAT %</tr></thead><tbody id=lines>{rows('line', LINE, data.get('lines', []))}</tbody></table></div><button type=button data-add=lines>Add a line</button>"
            f"<h2>VAT</h2><div class=rows><table{mark('vat')}><thead><tr><th>Rate %<th>Net amount<th>VAT</tr></thead><tbody id=vat>{rows('vat', VAT, data.get('vat', []))}</tbody></table></div><button type=button data-add=vat>Add a rate</button>"
            f"<div class=last>{add}<button class=main>Approve</button></div></form>"
            f"<form method=post action=/documents/{doc['id']}/reject class='card row'>{hidden}<input type=hidden name=seconds value=0><label>Reason for rejecting<input name=reason required maxlength=300></label><button class=danger>Reject</button></form>"
        )

    def reading(doc: dict, data: dict) -> str:
        if not data:
            return "<p class='card quiet'>No values were read from this file.</p>"
        shown = {name: money(data[name], data.get("currency") or "") if name in NUMBERS else e(data[name]) for name in LABELS if data.get(name)}
        fields = "".join(f"<dt>{LABELS[name].split(' (YYYY')[0]}</dt><dd>{value}</dd>" for name, value in shown.items())
        lines = [[e(x["description"]), e(x["quantity"]), money(x["unit_price"]) if x["unit_price"] else "", money(x["amount"]) if x["amount"] else "", e(x["vat_rate"])] for x in data["lines"]]
        return f"<dl class=card>{fields}</dl><h2>Lines</h2>{table(['Description', '#Quantity', '#Unit price', '#Net amount', '#VAT %'], lines)}"

    def show(doc_id: int, said: str = "", data: dict | None = None, status: int = 200) -> HTMLResponse:
        doc = find(doc_id)
        data = data if data is not None else json.loads(doc["data"] or "{}")
        pictures = (
            "".join(
                f"<img src='/documents/{doc_id}/pages/{i}' alt='Page {i + 1} of the document'>"
                for i in range(doc["pages"])
            )
            or "<p style='padding:16px'>This file has no page that can be shown.</p>"
        )
        body = editor(doc, data, said) if doc["status"] == "review" else reading(doc, data)
        steps = [[local(r["at"], "%d %b, %H:%M:%S"), e(r["step"]), e(r["detail"]), f"<span class=problem>{e(r['error'])}</span>" if r["error"] else ""] for r in store.rows("SELECT * FROM log WHERE document=? ORDER BY id", doc_id)]
        by = f"<span class=quiet>{'automatically' if doc['decided_by'] == 'automatic' else 'by ' + e(doc['decided_by'])}</span>" if doc["decided_by"] else ""
        why = f"<span>Reason: {e(doc['reject_reason'])}</span>" if doc["reject_reason"] else ""
        extra = f"<a class=button href='/documents/{doc_id}/business-central.json'>Business Central format</a>" if doc["status"] == "approved" else ""
        return page(
            doc["filename"],
            f"<div class=go>{tag(*STATUS[doc['status']])}{by}{why}<a class=button href='/documents/{doc_id}/original'>Download the original</a>{extra}</div>"
            f"<div class=two><div class=doc>{pictures}</div><div>{body}</div></div>"
            f"<details><summary>What happened</summary>{table(['Time', 'Step', 'Detail', 'Problem'], steps)}</details>",
            status,
            at="/" if doc["status"] == "review" else "/documents",
        )

    @app.get("/documents/{doc_id}", dependencies=[Depends(staff)])
    def one_document(doc_id: int):
        return show(doc_id)

    @app.get("/documents/{doc_id}/pages/{number}", dependencies=[Depends(staff)])
    def picture(doc_id: int, number: int):
        try:
            return Response(page_image((s.files / find(doc_id)["sha256"]).read_bytes(), number), media_type="image/png")
        except Unreadable as err:
            raise HTTPException(404) from err

    @app.get("/documents/{doc_id}/original", dependencies=[Depends(staff)])
    def original(doc_id: int):
        doc = find(doc_id)
        name = re.sub(r"[^A-Za-z0-9._-]", "_", doc["filename"])
        return Response(
            (s.files / doc["sha256"]).read_bytes(),
            media_type="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="{name}"'},
        )

    def seconds(form) -> float:
        try:
            return min(max(float(form.get("seconds", 0)), 0), 3600)
        except ValueError:
            return 0

    @app.post("/documents/{doc_id}/approve")
    def approve(doc_id: int, form=Depends(our_form), who: str = Depends(staff)):
        doc = find(doc_id)
        if doc["status"] != "review":
            return show(doc_id)
        try:
            invoice = from_form(form, json.loads(doc["data"] or "{}"))
        except ValidationError as err:
            field = str(err.errors()[0]["loc"][0]).replace("_", " ")
            raw = {k: form.get(k, "") for k in LABELS} | {"document_type": form.get("document_type")}
            raw |= {
                name: [
                    dict(zip(cols, r, strict=True))
                    for r in zip(*(form.getlist(f"{p}_{c}") for c in cols), strict=True)
                    if any(r)
                ]
                for name, p, cols in [("lines", "line", LINE), ("vat", "vat", VAT)]
            }
            return show(
                doc_id, f"Please correct {field}. Dates look like 2026-12-31 and amounts like 1234.50.", raw, 422
            )
        pipe.correct(doc_id, invoice)
        try:
            if form.get("add_supplier"):
                add_supplier(invoice)
            pipe.approve(doc_id, invoice, who, seconds(form))
        except CannotApprove as err:
            return show(doc_id, str(err), status=409)
        return RedirectResponse("/?done=approved", 303)

    def add_supplier(invoice: Invoice) -> None:
        name = invoice.supplier_name or ""
        same = store.one("SELECT * FROM suppliers WHERE key=?", key_of(name))
        if same and same["vat_number"] != key_of(invoice.supplier_vat_number):
            raise CannotApprove(
                f"{same['name']} is already in the list with VAT number {same['vat_number']}. Check whether this invoice is genuine, then correct it here or on the Suppliers page."
            )
        if key_of(name):
            store.add_supplier({"name": name, "vat_number": invoice.supplier_vat_number, "iban": invoice.supplier_iban})

    @app.post("/documents/{doc_id}/reject")
    def reject(doc_id: int, form=Depends(our_form), who: str = Depends(staff)):
        find(doc_id)
        pipe.reject(doc_id, str(form.get("reason", "")).strip() or "no reason given", who, seconds(form))
        return RedirectResponse("/?done=rejected", 303)

    # ---- suppliers ----
    @app.get("/suppliers", dependencies=[Depends(staff)])
    def suppliers(saved: int = 0):
        columns = [
            ("vat_number", "VAT number"),
            ("iban", "Bank account (IBAN)"),
            ("account_id", "Expense account in QuickBooks"),
            ("bc_vendor", "Business Central vendor number"),
        ]
        rows = [
            [f"<b>{e(x['name'])}</b>"]
            + [f"<input form=s{x['id']} name={c} aria-label='{label}, {e(x['name'])}' value='{e(x[c])}'>" for c, label in columns]
            + [f"<form id=s{x['id']} method=post action=/suppliers/{x['id']}>{hidden}<button>Save</button></form>"]
            for x in store.rows("SELECT * FROM suppliers ORDER BY name")
        ]
        intro = "<p class=quiet>Invoices from these companies can be approved automatically. Confirm a changed bank account by phone before you save it.</p>"
        return page("Suppliers", f"<div class=inputs>{intro}{table(['Name', *(label for _, label in columns), ''], rows)}</div>", done="Saved." if saved else "")

    @app.post("/suppliers/{supplier_id}")
    def save_supplier(supplier_id: int, form=Depends(our_form), who: str = Depends(staff)):
        clean = lambda name: str(form.get(name, "")).strip()[:60]  # noqa: E731
        store.run(
            "UPDATE suppliers SET vat_number=?, iban=?, account_id=?, bc_vendor=? WHERE id=?",
            key_of(clean("vat_number")),
            key_of(clean("iban")),
            clean("account_id"),
            clean("bc_vendor"),
            supplier_id,
        )
        store.log(None, "supplier edited", f"{supplier_id} by {who}")
        return RedirectResponse("/suppliers?saved=1", 303)

    # ---- numbers and exports ----
    @app.get("/report", dependencies=[Depends(staff)])
    def report():
        days = store.rows("SELECT DISTINCT substr(received_at, 1, 10) d FROM documents ORDER BY d DESC LIMIT 30")
        numbers = [(x["d"], pipe.day_numbers(date.fromisoformat(x["d"]))) for x in days]
        keys = [("received", "#Received"), ("automatic", "#Approved automatically"), ("by_person", "#By a person"), ("rejected", "#Rejected"), ("flagged", "#Flagged"), ("minutes", "#Minutes to result"), ("review_minutes", "#Minutes per review")]
        total = {k: sum(n[k] or 0 for _, n in numbers) for k in ("received", "automatic", "by_person", "rejected", "flagged")}
        share = f"{100 * total['automatic'] / total['received']:.0f}%" if total["received"] else "-"
        boxes = figures([(total["received"], "documents received"), (share, "approved automatically"), (total["by_person"], "approved by a person"), (total["rejected"], "rejected"), (total["flagged"], "flagged for a check")])
        rows = [[date.fromisoformat(d).strftime("%d %b %Y").lstrip("0"), *(e(n[k]) for k, _ in keys)] for d, n in numbers]
        read = store.one("SELECT COUNT(*) c FROM documents WHERE extracted != ''")["c"]
        fixed = store.rows("SELECT field, COUNT(DISTINCT document) c FROM corrections GROUP BY field ORDER BY c DESC") if read else []
        wrong = [[e(LABELS.get(r["field"], r["field"])), r["c"], f"{round(100 * r['c'] / read)}%"] for r in fixed]
        reasons: dict[str, int] = {}
        for x in store.rows("SELECT flags FROM documents WHERE flags != '[]'"):
            for code in {f["code"] for f in json.loads(x["flags"])}:
                reasons[code] = reasons.get(code, 0) + 1
        why = [[e(k.replace("_", " ").capitalize()), v] for k, v in sorted(reasons.items(), key=lambda i: -i[1])]
        return page(
            "Report",
            f"<h2 class=first>{'The last day' if len(days) == 1 else f'The last {len(days)} days'} with documents</h2>{boxes}{table(['Day', *(label for _, label in keys)], rows)}"
            f"<div class=two><div><h2>Why documents were flagged</h2>{table(['Reason', '#Documents'], why)}</div>"
            f"<div><h2>What people corrected</h2>{table(['Field', '#Documents', '#Share'], wrong, f'No corrections in {read} documents read by the AI.')}</div></div>",
        )

    def approved_rows():
        for x in store.rows("SELECT document FROM approved ORDER BY n"):
            doc, invoice, supplier, _ = pipe._approved(x["document"])
            yield doc, invoice, supplier

    @app.get("/export/{name}.csv", dependencies=[Depends(staff)])
    def csv_file(name: str):
        if name == "invoices":
            text = export.to_csv(
                export.INVOICE_COLUMNS,
                [export.invoice_row(d, i, sup, s.config["sample_data"], pipe.link(d)) for d, i, sup in approved_rows()],
            )
        elif name == "lines":
            text = export.to_csv(
                export.LINE_COLUMNS,
                [r for d, i, sup in approved_rows() for r in export.line_rows(d, i, sup, pipe.account(sup))],
            )
        else:
            raise HTTPException(404)
        return Response(
            text,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{name}.csv"'},
        )

    @app.get("/documents/{doc_id}/business-central.json", dependencies=[Depends(staff)])
    def business_central(doc_id: int):
        if find(doc_id)["status"] != "approved":
            raise HTTPException(404)
        _, invoice, supplier, _ = pipe._approved(doc_id)
        return export.business_central(invoice, supplier, pipe.account(supplier))

    return app
