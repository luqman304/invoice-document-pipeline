"""From a received file to an approved row: read, check, decide, write."""

import hashlib
import json
import logging
import threading
import time
from datetime import UTC, date, datetime, timedelta

from . import export, rules
from .extract import ExtractionProblem, Extractor, ModelDown
from .files import Unreadable, open_document
from .model import FIELDS, Invoice, schema
from .services import Ocr, QuickBooks, ServiceError, Sheets, Slack
from .store import key_of, now_iso

log = logging.getLogger("invoices")
TABS = {"Invoices": export.INVOICE_COLUMNS, "Lines": export.LINE_COLUMNS, "Daily": export.DAY_COLUMNS}
MAX_BYTES = 20_000_000
NEEDED_TO_APPROVE = [
    "supplier_name",
    "invoice_number",
    "invoice_date",
    "currency",
    "total_net",
    "total_vat",
    "total_gross",
]


class CannotApprove(Exception):
    pass


class Pipeline:
    def __init__(self, settings, store, clock=lambda: datetime.now(UTC)):
        self.s, self.store, self.clock = settings, store, clock
        self.rules = settings.config["rules"]
        self.ocr, self.extractor, self.sheets = Ocr(settings), Extractor(settings), Sheets(settings)
        self.quickbooks, self.slack = QuickBooks(settings, store), Slack(settings)
        self.stop, self.wake, self.lock = threading.Event(), threading.Event(), threading.Lock()

    # ---- intake ----
    def receive(self, source: str, source_id: str, filename: str, raw: bytes, link: str = "") -> dict:
        """Keeps the original first. The same delivery sent twice is recognised by its source id."""
        digest = hashlib.sha256(raw).hexdigest()
        path = self.s.files / digest
        if not path.exists():
            part = path.with_suffix(f".{threading.get_ident()}")
            part.write_bytes(raw)
            part.replace(path)
        new = self.store.run(
            "INSERT OR IGNORE INTO documents (source, source_id, link, filename, sha256, received_at) VALUES (?,?,?,?,?,?)",
            source,
            source_id,
            link,
            filename[:200] or "document",
            digest,
            now_iso(),
        )
        doc = self.store.one("SELECT * FROM documents WHERE source=? AND source_id=?", source, source_id)
        if new:
            self.store.log(doc["id"], "received", f"{source}, {len(raw)} bytes")
        self.wake.set()
        return {"document": doc["id"], "new": bool(new), "status": doc["status"]}

    # ---- processing ----
    def process(self, doc_id: int) -> None:
        doc = self.store.one("SELECT * FROM documents WHERE id=?", doc_id)
        if doc["status"] != "received":
            return
        try:
            self._process(doc)
        except ModelDown as e:
            attempts = doc["attempts"] + 1
            if attempts >= 8:
                self._to_review(
                    doc,
                    [
                        rules.flag(
                            "not_extracted", "The AI service could not be reached. Please fill in the fields by hand."
                        )
                    ],
                )
            else:
                self.store.run(
                    "UPDATE documents SET attempts=?, next_at=? WHERE id=?",
                    attempts,
                    time.time() + min(1800, 15 * 2**attempts),
                    doc_id,
                )
            self.store.log(doc_id, "extraction", "waiting to try again" if attempts < 8 else "gave up", str(e)[:500])
            self.alert("ai", f"The AI service is failing, so new invoices are waiting. Nothing is lost. {str(e)[:200]}")
        except Exception as e:  # a bug must not stop the next document
            log.exception("document %s failed", doc_id)
            self._to_review(
                doc,
                [
                    rules.flag(
                        "not_extracted",
                        f"This document could not be processed ({type(e).__name__}). Please fill in the fields by hand.",
                    )
                ],
            )
            self.store.log(doc_id, "processing", "", f"{type(e).__name__}: {e}"[:500])
            self.alert("bug", f"Document {doc_id} stopped with an unexpected error: {type(e).__name__}.")

    def _process(self, doc: dict) -> None:
        raw = (self.s.files / doc["sha256"]).read_bytes()
        try:
            opened = open_document(raw, self.rules["max_pages"])
        except Unreadable as e:
            self.store.log(doc["id"], "opened", "", str(e))
            return self._to_review(doc, [rules.flag("unreadable_document", f"This file cannot be read: {e}.")])
        self.store.run("UPDATE documents SET kind=?, pages=? WHERE id=?", opened.kind, opened.pages, doc["id"])
        text, provider = opened.text, "text in the PDF"
        if len(text) < 40:  # a scan or a photo
            provider = self.s.config["ocr"]
            try:
                text = self.ocr.read(opened)
            except (ServiceError, KeyError, ValueError) as e:
                self.store.log(doc["id"], "ocr", "continuing with the picture only", str(e)[:300])
                self.alert(
                    "ocr", f"OCR ({provider}) is failing. Documents are still read from the picture. {str(e)[:200]}"
                )
                text, provider = "", "failed"
        self.store.run("UPDATE documents SET ocr=? WHERE id=?", provider, doc["id"])
        self.store.log(doc["id"], "text", f"{provider}, {len(text)} characters")
        try:
            invoice, used = self.extractor.read(opened, text)
        except ExtractionProblem as e:
            self.store.log(doc["id"], "extraction", "", str(e))
            return self._to_review(
                doc,
                [
                    rules.flag(
                        "not_extracted",
                        f"The fields could not be read automatically: {e}. Please fill them in by hand.",
                    )
                ],
            )
        self.store.run("UPDATE documents SET extracted=?, data=?, model=?, tokens_in=?, tokens_out=? WHERE id=?",
                       invoice.model_dump_json(), invoice.model_dump_json(), used["model"], used["tokens_in"], used["tokens_out"], doc["id"])  # fmt: skip
        self.store.log(doc["id"], "extraction", used)
        flags = self.check(doc["id"], invoice, text)
        self.store.log(doc["id"], "validation", [f["code"] for f in flags] or "all checks passed")
        if flags:
            return self._to_review(doc, flags)
        try:
            self.approve(doc["id"], invoice, "automatic")
        except CannotApprove as e:
            self._to_review(doc, [rules.flag("duplicate_number", str(e), "invoice_number")])

    def check(self, doc_id: int, invoice: Invoice, text: str = "") -> list[dict]:
        supplier = self.store.find_supplier(invoice.supplier_name or "", invoice.supplier_vat_number or "")
        today = self.clock().astimezone(self.s.tz).date()
        return rules.check(
            invoice,
            rules=self.rules,
            supplier=supplier,
            today=today,
            duplicate_of=self.duplicate_of(doc_id, invoice),
            text=text,
        )

    def supplier_key(self, invoice: Invoice) -> str:
        supplier = self.store.find_supplier(invoice.supplier_name or "", invoice.supplier_vat_number or "")
        return supplier["key"] if supplier else key_of(invoice.supplier_name or "")

    def duplicate_of(self, doc_id: int, invoice: Invoice) -> int | None:
        """Also compares with invoices still waiting for review, so two copies in one batch do not both look new."""
        number, supplier = key_of(invoice.invoice_number or ""), self.supplier_key(invoice)
        if not number:
            return None
        for other in self.store.rows(
            "SELECT id, data FROM documents WHERE id < ? AND status IN ('approved','review') AND data != '' ORDER BY id",
            doc_id,
        ):
            seen = Invoice.model_validate_json(other["data"])
            if key_of(seen.invoice_number or "") == number and self.supplier_key(seen) == supplier:
                return other["id"]
        return None

    def _to_review(self, doc: dict, flags: list[dict]) -> None:
        self.store.run(
            "UPDATE documents SET status='review', flags=?, finished_at=? WHERE id=? AND status='received'",
            json.dumps(flags, ensure_ascii=False),
            now_iso(),
            doc["id"],
        )
        reasons = "\n".join(f"• {f['message']}" for f in flags[:6])
        url = f"{self.s.get('PUBLIC_URL').rstrip('/')}/documents/{doc['id']}"
        self.store.enqueue(
            f"slack:review:{doc['id']}",
            "slack",
            {"text": f"*{escape(doc['filename'])}* needs a check\n{escape(reasons)}\n<{url}|Open it>"},
        )

    # ---- decisions ----
    def approve(self, doc_id: int, invoice: Invoice, who: str, seconds: float = 0) -> None:
        missing = [f.replace("_", " ") for f in NEEDED_TO_APPROVE if not getattr(invoice, f)]
        if missing:
            raise CannotApprove("Fill in first: " + ", ".join(missing))
        if invoice.document_type == "other":
            raise CannotApprove("Set the document type to invoice or credit note, or reject it.")
        supplier = self.store.find_supplier(invoice.supplier_name, invoice.supplier_vat_number or "")
        if not supplier:
            raise CannotApprove("This supplier is not in the list. Tick 'add this supplier' or correct the name.")
        number = key_of(invoice.invoice_number)
        if not number:
            raise CannotApprove("The invoice number needs at least one letter or digit.")
        with self.store.transaction() as db:
            taken = db.execute(
                "SELECT document FROM approved WHERE supplier_key=? AND number_key=?", (supplier["key"], number)
            ).fetchone()
            if taken:
                raise CannotApprove(
                    f"Invoice {invoice.invoice_number} from this supplier is already approved (document {taken['document']}). It cannot be written twice."
                )
            done = db.execute("UPDATE documents SET status='approved', data=?, decided_by=?, decided_at=?, finished_at=COALESCE(finished_at, ?), review_seconds=? WHERE id=? AND status IN ('received','review')",
                              (invoice.model_dump_json(), who, now_iso(), now_iso(), seconds, doc_id)).rowcount  # fmt: skip
            if not done:
                raise CannotApprove("This document has already been decided.")
            last = db.execute("SELECT COALESCE(MAX(first_line + lines), 2) FROM approved").fetchone()[0]
            db.execute(
                "INSERT INTO approved (document, supplier_key, number_key, first_line, lines) VALUES (?,?,?,?,?)",
                (doc_id, supplier["key"], number, last, len(invoice.lines)),
            )
            self.store.enqueue(f"sheet:{doc_id}", "sheet", {"document": doc_id}, db)
            if self.s.quickbooks_on:
                self.store.enqueue(f"quickbooks:{doc_id}", "quickbooks", {"document": doc_id}, db)
        self.store.log(doc_id, "approved", who)
        self.wake.set()

    def correct(self, doc_id: int, invoice: Invoice) -> int:
        """Stores what a person changed, field by field. This is also the record of where the AI goes wrong."""
        doc = self.store.one("SELECT * FROM documents WHERE id=?", doc_id)
        before, after = json.loads(doc["data"] or "{}"), invoice.model_dump()
        changes = [
            (f, before.get(f), after[f])
            for f in ["document_type", *FIELDS, "lines", "vat"]
            if before.get(f) != after[f]
        ]
        for f, old, new in changes:
            self.store.run(
                "INSERT INTO corrections (document, field, before, after, at) VALUES (?,?,?,?,?)",
                doc_id,
                f,
                json.dumps(old, ensure_ascii=False),
                json.dumps(new, ensure_ascii=False),
                now_iso(),
            )
        if changes:
            self.store.run(
                "UPDATE documents SET data=? WHERE id=? AND status='review'", invoice.model_dump_json(), doc_id
            )
            self.store.log(doc_id, "corrected", [f for f, _, _ in changes])
        return len(changes)

    def reject(self, doc_id: int, reason: str, who: str, seconds: float) -> bool:
        done = self.store.run(
            "UPDATE documents SET status='rejected', reject_reason=?, decided_by=?, decided_at=?, review_seconds=? WHERE id=? AND status='review'",
            reason[:300],
            who,
            now_iso(),
            seconds,
            doc_id,
        )
        if done:
            self.store.log(doc_id, "rejected", reason)
        return bool(done)

    # ---- background work ----
    def loop(self) -> None:
        while not self.stop.is_set():
            self.wake.wait(2)
            self.wake.clear()
            try:
                self.tick()
            except Exception:
                log.exception("background run failed")

    def tick(self) -> None:
        with self.lock:
            self.store.set_setting("worker_seen", str(time.time()))
            for doc in self.store.rows(
                "SELECT id FROM documents WHERE status='received' AND next_at<=? ORDER BY id LIMIT 20", time.time()
            ):
                self.process(doc["id"])
                self.store.set_setting("worker_seen", str(time.time()))
            self.daily_summary()
            self.deliver()

    def deliver(self) -> None:
        for row in self.store.rows(
            "SELECT * FROM outbox WHERE status='waiting' AND next_at<=? ORDER BY id LIMIT 100", time.time()
        ):
            payload = json.loads(row["payload"])
            try:
                getattr(self, "_do_" + row["kind"])(payload)
            except (ServiceError, KeyError, ValueError) as e:
                attempts = row["attempts"] + 1
                final = attempts >= 12
                self.store.run(
                    "UPDATE outbox SET attempts=?, status=?, next_at=?, error=? WHERE id=?",
                    attempts,
                    "failed" if final else "waiting",
                    time.time() + min(3600, 5 * 2**attempts),
                    str(e)[:300],
                    row["id"],
                )
                self.store.log(
                    payload.get("document"),
                    f"write to {row['kind']}",
                    "gave up" if final else "will try again",
                    str(e)[:300],
                )
                if row["kind"] != "slack":
                    self.alert(
                        row["kind"],
                        f"Writing to {row['kind']} is failing. Approved invoices are safe and will be written later. {str(e)[:200]}",
                    )
            else:
                self.store.run("UPDATE outbox SET status='done', error='' WHERE id=?", row["id"])
                if payload.get("document"):
                    self.store.log(payload["document"], f"written to {row['kind']}")

    def _approved(self, doc_id: int) -> tuple[dict, Invoice, dict, dict]:
        doc = self.store.one("SELECT * FROM documents WHERE id=?", doc_id)
        invoice = Invoice.model_validate_json(doc["data"])
        place = self.store.one("SELECT * FROM approved WHERE document=?", doc_id)
        return doc, invoice, self.store.one("SELECT * FROM suppliers WHERE key=?", place["supplier_key"]), place

    def link(self, doc: dict) -> str:
        return doc["link"] or f"{self.s.get('PUBLIC_URL').rstrip('/')}/documents/{doc['id']}"

    def account(self, supplier: dict) -> str:
        return supplier["account_id"] or self.s.config["quickbooks"]["expense_account_id"]

    def _do_sheet(self, p: dict) -> None:
        doc, invoice, supplier, place = self._approved(p["document"])
        self.sheets.prepare(TABS)
        self.sheets.write(
            "Invoices",
            place["n"] + 1,
            [export.invoice_row(doc, invoice, supplier, self.s.config["sample_data"], self.link(doc))],
        )
        if invoice.lines:
            self.sheets.write(
                "Lines", place["first_line"], export.line_rows(doc, invoice, supplier, self.account(supplier))
            )

    def _do_quickbooks(self, p: dict) -> None:
        doc, invoice, supplier, _ = self._approved(p["document"])
        if invoice.document_type == "credit_note":
            self.store.log(doc["id"], "quickbooks", "credit notes are not sent, please enter it by hand")
            return self.alert(
                f"credit-{doc['id']}",
                f"Credit note {invoice.invoice_number} was approved. Please enter it in QuickBooks by hand.",
            )
        bill = export.quickbooks_bill(invoice, supplier, self.s.config["quickbooks"])
        bill_id = self.quickbooks.create_bill(bill, supplier, f"invoice-{doc['id']}-{doc['sha256'][:16]}")
        self.store.run("UPDATE approved SET quickbooks_id=? WHERE document=?", bill_id, doc["id"])

    def _do_slack(self, p: dict) -> None:
        self.slack.send(p["text"])

    def _do_day(self, p: dict) -> None:
        self.sheets.prepare(TABS)
        self.sheets.write("Daily", p["row"], [p["values"]])

    def alert(self, key: str, text: str, minutes: int = 30) -> None:
        self.store.enqueue(
            f"slack:alert:{key}:{int(time.time() // (minutes * 60))}", "slack", {"text": f":warning: {escape(text)}"}
        )

    # ---- reports ----
    def day_numbers(self, day: date) -> dict:
        start = datetime(day.year, day.month, day.day, tzinfo=self.s.tz).astimezone(UTC)
        end = start + timedelta(days=1)
        docs = self.store.rows(
            "SELECT * FROM documents WHERE received_at >= ? AND received_at < ?", start.isoformat(), end.isoformat()
        )
        minutes = [
            (datetime.fromisoformat(x["finished_at"]) - datetime.fromisoformat(x["received_at"])).total_seconds() / 60
            for x in docs
            if x["finished_at"]
        ]
        reviews = [x["review_seconds"] / 60 for x in docs if x["review_seconds"]]
        return {
            "received": len(docs),
            "automatic": sum(x["status"] == "approved" and x["decided_by"] == "automatic" for x in docs),
            "by_person": sum(x["status"] == "approved" and x["decided_by"] != "automatic" for x in docs),
            "rejected": sum(x["status"] == "rejected" for x in docs),
            "flagged": sum(x["flags"] != "[]" for x in docs),
            "waiting": self.store.one("SELECT COUNT(*) c FROM documents WHERE status='review'")["c"],
            "minutes": round(sum(minutes) / len(minutes), 2) if minutes else 0,
            "review_minutes": round(sum(reviews) / len(reviews), 2) if reviews else 0,
        }

    def daily_summary(self) -> None:
        now = self.clock().astimezone(self.s.tz)
        day = now.date() if now.hour >= self.s.config["summary_hour"] else now.date() - timedelta(days=1)
        last = self.store.setting("last_summary")
        if not last:  # first start: begin with today, not with a day before the system existed
            return self.store.set_setting("last_summary", (now.date() - timedelta(days=1)).isoformat())
        if day.isoformat() <= last:
            return
        x = self.day_numbers(day)
        number = int(self.store.setting("summaries", "0")) + 1
        self.store.enqueue(
            f"day:{day}",
            "day",
            {
                "row": number + 1,
                "values": [day.isoformat(), *x.values(), "yes" if self.s.config["sample_data"] else ""],
            },
        )
        self.store.enqueue(f"slack:day:{day}", "slack", {"text": f"*Invoices on {day}*\n{x['received']} received, {x['automatic']} approved automatically, {x['by_person']} by a person, {x['flagged']} flagged, {x['rejected']} rejected.\n"
            f"{x['waiting']} waiting for review. Average time from arrival to result: {x['minutes']} minutes. Average review: {x['review_minutes']} minutes."})  # fmt: skip
        self.store.set_setting("summaries", str(number))
        self.store.set_setting("last_summary", day.isoformat())

    def health(self) -> dict:
        failing = self.store.one(
            "SELECT COUNT(*) c FROM outbox WHERE status='failed' OR (status='waiting' AND attempts>0)"
        )["c"]
        stuck = self.store.one("SELECT COUNT(*) c FROM documents WHERE status='received' AND attempts>0")["c"]
        worker = time.time() - float(self.store.setting("worker_seen", "0")) < 600
        ok = worker and not failing and not stuck
        return {
            "status": "ok" if ok else "failing",
            "worker": "ok" if worker else "stopped",
            "writes_failing": failing,
            "documents_waiting_for_ai": stuck,
        }


def escape(text: str) -> str:
    return str(text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


assert set(FIELDS) <= set(schema()["properties"])
