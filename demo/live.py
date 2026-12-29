"""The public demo of the invoice pipeline. Every visitor works on a private copy.

    python -m demo.live          (PORT, PUBLIC_URL)

With ANTHROPIC_API_KEY set, the real AI reads what visitors upload. DEMO_DAILY_USD limits all visitors together, until the server restarts, so set a limit at Anthropic as well.
"""

import itertools
import os
import re
import shutil
import tempfile
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import uvicorn
from fastapi import Depends, HTTPException
from fastapi.responses import FileResponse, RedirectResponse

from invoices import settings
from invoices.app import create_app
from invoices.extract import ExtractionProblem
from invoices.look import e, table, tag
from sandbox.vendors import SET, Vendors

from .rooms import Page, Room, Rooms
from .simple_reader import read

SHOWN = 8  # rows of each list on the page about the other systems
NEW = Path(__file__).parent / "new"
OFFERS = {
    "moreau-fm-2026-1240.pdf": "A normal invoice from a known supplier. It passes every check and is approved without a person.",
    "northwind-nw-89015.pdf": "The total on this invoice is wrong by 10 euros. It goes to a person.",
    "delta-ds-0112.pdf": "This supplier is not in the list yet. It goes to a person, who can add the supplier.",
}
USD_IN, USD_OUT = 4 / 1e6, 20 / 1e6  # Claude Opus 5.6, dollars per token


def page(key: str) -> Page:
    reader = "The AI: a simple program with fixed rules reads typed PDFs. In the real system, Claude reads any layout, scans and photos."
    return Page(
        title="Invoice and document processing",
        summary="Supplier invoices arrive by email or from a folder, are read, checked and written to a sheet and to QuickBooks. Only the ones with a problem wait for a person. The company, Atelier Lumen, and its 21 sample documents are fictional.",
        entries={"staff": "Open the demo"},
        try_this=[
            "Open an invoice under To check. The page shows the document, the fields and the reason why a person has to look.",
            "Correct a field and approve it, then look at what the sheet and QuickBooks received.",
            "Send a new invoice, from the page “Send an invoice”, or upload your own PDF.",
        ],
        real=["Every check, the duplicate protection and the review page", "The queue that writes each invoice exactly once", "Opening PDFs, scans and photos"],
        stand_in=([] if key else [reader]) + ["QuickBooks, Google Sheets, Slack and the email inbox", "The text recognition for scans"],
        code="https://github.com/luqman304/invoice-document-pipeline",
        accent="#0b5cad",
    )


def outside(app, v: Vendors) -> None:
    """Pages that exist only in the demo: they show what the other systems received, and let a visitor send an invoice."""
    look, store, pipe = app.state.look, app.state.store, app.state.pipe
    links = [("/", "Back to the invoices"), ("/demo/send", "Send an invoice"), ("/demo/outside", "What the other systems received")]
    signed_in = [Depends(look.staff)]

    @app.get("/demo/send", dependencies=signed_in)
    def send(sent: int = 0):
        note = ""
        if sent and (doc := store.one("SELECT * FROM documents WHERE id=?", sent)):
            text = {"received": "is being read", "approved": "was approved automatically", "review": "waits for a person"}.get(doc["status"], "was handled")
            note = f"<p class='note good' role=status>{e(doc['filename'])} arrived and {text}. <a href='/documents/{sent}'>Open it</a></p>"
        cards = "".join(
            f"<div class=card><h2 class=first>{e(name)}</h2><p>{e(text)}</p><div class=go><form method=post action='/demo/send/{name}'><button class=main>Send it by email</button></form><a class=button href='/demo/files/{name}'>Look at the PDF</a></div></div>"
            for name, text in OFFERS.items()
        )
        return look.page("Send an invoice", f"{note}<p>Each button does what a supplier's email does in the real system.</p>{cards}<p class=quiet>To try your own file, use the upload field under To check.</p>", links)

    @app.get("/demo/files/{name}", dependencies=signed_in)
    def file(name: str):
        if name not in OFFERS:
            raise HTTPException(404)
        return FileResponse(NEW / name, media_type="application/pdf", content_disposition_type="inline")

    @app.post("/demo/send/{name}", dependencies=signed_in)
    def arrive(name: str):
        if name not in OFFERS:
            raise HTTPException(404)
        times = store.one("SELECT COUNT(*) c FROM documents WHERE filename=?", name)["c"]
        doc = pipe.receive("email", f"{name}-{times}", name, (NEW / name).read_bytes())["document"]
        until = time.monotonic() + 8
        while store.one("SELECT status FROM documents WHERE id=?", doc)["status"] == "received" and time.monotonic() < until:
            time.sleep(0.1)
        return RedirectResponse(f"/demo/send?sent={doc}", 303)

    @app.get("/demo/outside", dependencies=signed_in)
    def received():
        with v.lock:
            posts, bills, names = list(v.slack_posts), dict(v.bills), {i: n for n, i in v.vendors.items()}
            sheets = {t: [rows[r] for r in sorted(rows)] for t, rows in v.sheets.items()}

        def slack(text: str) -> str:
            text = re.sub(r"&lt;(\S+?)\|(.+?)&gt;", r"<a href='\1'>\2</a>", e(text).replace("&amp;", "&"))
            return "<div class=card style='margin-bottom:10px;padding:14px 18px'>" + re.sub(r"\*(.+?)\*", r"<b>\1</b>", text).replace("\n", "<br>") + "</div>"

        def sheet(rows: list[list]) -> str:
            newest = [[e(x) for x in r] for r in rows[:0:-1][:SHOWN]]
            return f"<div class=sheet>{table(rows[0], newest)}</div>" + (f"<p class='quiet small'>The newest {SHOWN} of {len(rows) - 1} rows.</p>" if len(rows) - 1 > SHOWN else "")

        books = [
            [e(b["DocNumber"]), e(names.get(b["VendorRef"]["value"])), e(b.get("TxnDate")), e(b.get("DueDate")), f"{sum(x['Amount'] for x in b['Line']):,.2f}"]
            for _, b in sorted(bills.items(), key=lambda i: -int(i[0]))[:SHOWN]
        ]
        body = f"<p>These systems are stand-ins that speak the same language as the real ones. Newest first. {tag('Private to you')}</p><h2>Slack</h2>{''.join(map(slack, posts[:-5:-1])) or '<p class=card>No messages.</p>'}"
        body += f"<h2>Bills in QuickBooks</h2>{table(['Number', 'Supplier', 'Date', 'Due', '#Total'], books, 'No bills.')}" + "".join(f"<h2>Google Sheet, tab {e(t)}</h2>{sheet(rows)}" for t, rows in sheets.items() if len(rows) > 1)
        return look.page("What the other systems received", body, links)


def create(folder: Path, url: str, key: str = "", daily_usd: float = 1.0, **rooms_options) -> tuple[Rooms, Callable[[], None]]:
    """The demo, and a function that fills the sample data every room is copied from."""
    first, numbers, spent = Vendors(reader=read), itertools.count(1), {}
    note = "[Public demo](/demo) with fictional companies. [Send an invoice](/demo/send) or see [what Slack, the sheet and QuickBooks received](/demo/outside)."
    note += "" if key else " No paid AI is connected: a simple program reads typed PDFs."

    def service(place: Path, v: Vendors, ai: str = ""):
        env = v.env(place) | {"PUBLIC_URL": url, "SAMPLE_NOTE": note} | ({"ANTHROPIC_API_KEY": ai, "ANTHROPIC_URL": "", "OCR": "none"} if ai else {})
        app = create_app(settings.load(env), background=False)
        extractor = app.state.pipe.extractor
        ask = extractor.read

        def within_budget(doc, text):
            today = datetime.now(UTC).date()
            if ai and spent.get(today, 0) >= daily_usd:
                raise ExtractionProblem("today's AI budget of this demo is used up")
            invoice, used = ask(doc, text)
            spent[today] = spent.get(today, 0) + (used["tokens_in"] * USD_IN + used["tokens_out"] * USD_OUT if ai else 0)
            return invoice, used

        extractor.read = within_budget
        return app

    def build(_: str):
        place = folder / f"room{next(numbers)}"
        shutil.copytree(folder / "sample", place)
        v = Vendors(like=first, reader=read)
        app = service(place, v, key)
        app.state.pipe.rules["max_pages"] = 5
        outside(app, v)

        def close():
            v.close()
            shutil.rmtree(place, ignore_errors=True)

        return Room(app, app.state.pipe.tick, close), "/", {"staff": app.state.look.ticket("Demo visitor")}

    rooms = Rooms(page(key), build, secure=url.startswith("https"), **rooms_options)

    def prepare() -> None:
        place = folder / "sample"
        place.mkdir(parents=True)
        app = service(place, first)
        for name in first.truth:
            app.state.pipe.receive("sample", name, name, (SET / name).read_bytes())
        while app.state.store.one("SELECT 1 FROM documents WHERE status='received'") or app.state.store.one("SELECT 1 FROM outbox WHERE status='waiting'"):
            app.state.pipe.tick()
        rooms.ready.set()

    return rooms, prepare


def main() -> None:
    port = int(os.environ.get("PORT", "8051"))
    url = (os.environ.get("PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL") or f"http://127.0.0.1:{port}").rstrip("/")
    rooms, prepare = create(Path(tempfile.mkdtemp(prefix="invoices-demo-")), url, os.environ.get("ANTHROPIC_API_KEY", ""), float(os.environ.get("DEMO_DAILY_USD", "1")))
    threading.Thread(target=prepare, daemon=True).start()
    print(f"Open {url}", flush=True)
    uvicorn.run(rooms, host="0.0.0.0" if os.environ.get("PORT") else "127.0.0.1", port=port, log_level="warning", proxy_headers=True, forwarded_allow_ips="*")


if __name__ == "__main__":
    main()
