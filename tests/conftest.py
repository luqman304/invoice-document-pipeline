import json
import re
from datetime import datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from invoices import settings
from invoices.app import create_app
from sandbox.vendors import Vendors

SET = Path(__file__).parent / "set"
TRUTH = json.loads((SET / "truth.json").read_text())


@pytest.fixture(scope="session")
def vendors():
    return Vendors()


class System:
    def __init__(self, vendors, tmp, now="2026-12-28T10:00:00+01:00", **extra):
        self.v, self.now = vendors, datetime.fromisoformat(now)
        key = tmp / "google.json"
        key.write_text(json.dumps(vendors.service_account()))
        u = vendors.url
        self.env = {
            "PUBLIC_URL": "https://invoices.example", "DATA_DIR": str(tmp / "data"), "ADMIN_PASSWORD": "sandbox-admin", "INTAKE_KEY": "sandbox-intake",
            "ANTHROPIC_URL": f"{u}/anthropic", "ANTHROPIC_API_KEY": "sandbox-anthropic", "MISTRAL_URL": f"{u}/mistral", "MISTRAL_API_KEY": "sandbox-mistral",
            "AZURE_DI_ENDPOINT": f"{u}/azure", "AZURE_DI_KEY": "sandbox-azure", "AZURE_POLL_SECONDS": "0.01",
            "GOOGLE_SERVICE_ACCOUNT_FILE": str(key), "GOOGLE_SHEETS_URL": f"{u}/sheetsapi", "GOOGLE_SHEET_ID": "sheet1",
            "QUICKBOOKS_REALM_ID": "42", "QUICKBOOKS_CLIENT_ID": "client", "QUICKBOOKS_CLIENT_SECRET": "secret", "QUICKBOOKS_REFRESH_TOKEN": "sandbox-refresh",
            "QUICKBOOKS_URL": f"{u}/quickbooks", "QUICKBOOKS_TOKEN_URL": f"{u}/qbtoken", "SLACK_URL": f"{u}/slack", "SLACK_BOT_TOKEN": "sandbox-slack", **extra,
        }  # fmt: skip
        self.start()

    def start(self):
        self.app = create_app(settings.load(self.env), clock=lambda: self.now, background=False)
        self.http = TestClient(self.app, follow_redirects=False)
        self.http.auth = ("marie", "sandbox-admin")
        self.store, self.pipe = self.app.state.store, self.app.state.pipe
        self.pipe.extractor.client.max_retries = 0

    def send(self, name, raw=None, source_id=None, key="sandbox-intake"):
        raw = (SET / name).read_bytes() if raw is None else raw
        r = self.http.post(
            "/intake",
            headers={"x-intake-key": key},
            files={"file": (name, raw)},
            data={
                "source": "drive",
                "source_id": source_id or name,
                "filename": name,
                "link": "https://drive.example/" + name,
            },
        )
        return r.json() | {"http": r.status_code}

    def settle(self):
        for _ in range(3):
            self.store.run("UPDATE outbox SET next_at=0 WHERE status='waiting' AND attempts>0")
            self.store.run("UPDATE documents SET next_at=0 WHERE status='received'")
            self.pipe.tick()

    def read(self, name, **kw):
        doc = self.send(name, **kw)["document"]
        self.settle()
        return self.doc(doc)

    def doc(self, doc_id):
        d = self.store.one("SELECT * FROM documents WHERE id=?", doc_id)
        return d | {"codes": [f["code"] for f in json.loads(d["flags"])], "data": json.loads(d["data"] or "{}")}

    def form(self, doc_id):
        """What the browser would send back from the review page if nobody changed anything."""
        page = self.http.get(f"/documents/{doc_id}").text.split("/approve ")[1].split("</form>")[0]
        import html

        out = {}
        for name, value in re.findall(r"<input[^>]*?name=(\w+)[^>]*?value='([^']*)'", page) + re.findall(
            r"<input type=hidden name=(\w+) value=(\w+)>", page
        ):
            out.setdefault(name, []).append(html.unescape(value))
        out["document_type"] = re.findall(r"<option value=(\w+) selected>", page) or ["invoice"]
        return out

    def rows(self, tab):
        return [r for n, r in sorted(self.v.sheets.get(tab, {}).items()) if n > 1]


@pytest.fixture
def system(vendors, tmp_path):
    vendors.reset()
    return System(vendors, tmp_path)


@pytest.fixture
def make(vendors, tmp_path):
    vendors.reset()
    return lambda **kw: System(vendors, tmp_path, **kw)
