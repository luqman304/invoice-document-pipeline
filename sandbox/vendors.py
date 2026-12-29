"""Local stand-in for Anthropic, Mistral, Azure, Google, QuickBooks and Slack, used by the tests. Never part of a client deployment.

It copies each service's request format and can break any of them: faults["quickbooks"] = 401 | 500 | "after" (does the work, then loses the answer).
The stand-in for the AI does not read anything. It recognises each test file and returns what is printed on it, so tests here say nothing about real reading accuracy.
"""

import base64
import copy
import hashlib
import json
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from invoices.files import Unreadable, open_document

SET = Path(__file__).resolve().parents[1] / "tests" / "set"


def error(status, text):
    return status, {"type": "error", "error": {"type": "sandbox", "message": text}}


class Vendors:
    def __init__(self, like: "Vendors | None" = None, reader=None):
        """`like`: starts with everything another stand-in has received so far. `reader`: reads files that are not in the test set."""
        self.lock, self.reader = threading.Lock(), reader
        if like:
            self.key, self.truth, self.known = like.key, like.truth, like.known
            self.reset()
            with like.lock:
                for name in ("sheets", "slack_posts", "vendors", "bills", "seen_requests", "refresh_token"):
                    setattr(self, name, copy.deepcopy(getattr(like, name)))
        else:
            self._recognise()
        self._serve()

    def _recognise(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.truth = json.loads((SET / "truth.json").read_text())
        self.known = {}
        for name, t in self.truth.items():
            try:
                doc = open_document((SET / name).read_bytes(), 20)
            except Unreadable:
                continue
            answer = dict(t["printed"])
            if t["type"] == "blurry scan":  # what a careful reader would say about this file
                answer |= {"unreadable_fields": ["due_date"]}
            self.known[hashlib.sha256(doc.raw).hexdigest()] = answer
        self.reset()

    def _serve(self):
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def handle_any(self):
                raw = self.rfile.read(int(self.headers.get("content-length") or 0))
                parts = urlsplit(self.path)
                name, _, rest = parts.path.lstrip("/").partition("/")
                fault = outer.faults.get(name)
                if isinstance(fault, int):
                    return self.answer(*error(fault, "Injected fault"))
                with outer.lock:
                    outer.calls.append((name, self.command, rest))
                    result = getattr(outer, name)(self.command, rest, parse_qs(parts.query), raw, self.headers)
                if fault == "after":
                    return self.answer(*error(503, "Injected fault after the work was done"))
                self.answer(*result)

            def answer(self, status, body, headers=()):
                data = body if isinstance(body, bytes) else json.dumps(body).encode()
                self.send_response(status)
                for k, v in headers:
                    self.send_header(k, v)
                self.send_header(
                    "content-type", "application/octet-stream" if isinstance(body, bytes) else "application/json"
                )
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = handle_any

            def log_message(self, *_):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def env(self, folder: Path) -> dict:
        """Settings that point the service at this stand-in."""
        (folder / "google.json").write_text(json.dumps(self.service_account()))
        u = self.url
        return {
            "DATA_DIR": str(folder / "data"), "ADMIN_PASSWORD": "sandbox-admin", "INTAKE_KEY": "sandbox-intake",
            "ANTHROPIC_URL": f"{u}/anthropic", "ANTHROPIC_API_KEY": "sandbox-anthropic", "MISTRAL_URL": f"{u}/mistral", "MISTRAL_API_KEY": "sandbox-mistral",
            "GOOGLE_SERVICE_ACCOUNT_FILE": str(folder / "google.json"), "GOOGLE_SHEETS_URL": f"{u}/sheetsapi", "GOOGLE_SHEET_ID": "sheet1",
            "QUICKBOOKS_REALM_ID": "42", "QUICKBOOKS_CLIENT_ID": "client", "QUICKBOOKS_CLIENT_SECRET": "secret", "QUICKBOOKS_REFRESH_TOKEN": "sandbox-refresh",
            "QUICKBOOKS_URL": f"{u}/quickbooks", "QUICKBOOKS_TOKEN_URL": f"{u}/qbtoken", "SLACK_URL": f"{u}/slack", "SLACK_BOT_TOKEN": "sandbox-slack",
        }  # fmt: skip

    def reset(self):
        self.sheets, self.slack_posts, self.vendors, self.bills, self.seen_requests = {}, [], {}, {}, {}
        self.prompts, self.calls, self.faults, self.override, self.refresh_token = [], [], {}, {}, "sandbox-refresh"
        self.jobs = {}

    def service_account(self) -> dict:
        pem = self.key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode()
        return {"client_email": "invoices@sandbox.example", "private_key": pem, "token_uri": f"{self.url}/token"}

    def text_of(self, raw: bytes) -> str:
        t = self.known.get(hashlib.sha256(raw).hexdigest())
        if not t:
            return ""
        lines = "\n".join(
            f"| {x['description']} | {x['quantity']} | {x['unit_price']} | {x['amount']} |" for x in t["lines"]
        )
        return f"# {t['supplier_name']}\n\n{t['invoice_number']} {t['invoice_date']}\n\n{lines}\n\nTotal {t['total_net']} {t['total_vat']} {t['total_gross']}"

    # ---- Anthropic ----
    def anthropic(self, method, path, query, raw, headers):
        if headers.get("authorization") != "Bearer sandbox-anthropic":
            return error(401, "bad key")
        body = json.loads(raw)
        assert path == "v1/messages" and body["output_config"]["format"]["type"] == "json_schema"
        self.prompts.append(body)
        source = body["messages"][0]["content"][0]["source"]
        file = base64.b64decode(source["data"])
        assert (source["media_type"] == "application/pdf") == file.startswith(b"%PDF")
        answer = self.known.get(hashlib.sha256(file).hexdigest()) or (self.reader(file) if self.reader else {})
        answer = answer | self.override.get("fields", {})
        stop = self.override.get("stop", "end_turn")
        text = self.override.get("text", json.dumps(answer))
        return 200, {"id": "msg_1", "type": "message", "role": "assistant", "model": body["model"], "stop_reason": stop, "stop_sequence": None,
                     "content": [] if stop == "refusal" else [{"type": "text", "text": text}], "usage": {"input_tokens": 3000, "output_tokens": 600}}  # fmt: skip

    # ---- OCR ----
    def mistral(self, method, path, query, raw, headers):
        if headers.get("authorization") != "Bearer sandbox-mistral":
            return error(401, "bad key")
        body = json.loads(raw)
        d = body["document"]
        assert path == "v1/ocr" and d["type"] in ("document_url", "image_url")
        file = base64.b64decode(d[d["type"]].split("base64,", 1)[1])
        return 200, {
            "pages": [{"index": 0, "markdown": self.text_of(file), "images": [], "dimensions": {}}],
            "model": body["model"],
            "usage_info": {"pages_processed": 1},
        }

    def azure(self, method, path, query, raw, headers):
        if headers.get("ocp-apim-subscription-key") != "sandbox-azure":
            return error(401, "bad key")
        if method == "POST":
            assert (
                path.endswith("prebuilt-layout:analyze")
                and query["api-version"] == ["2024-11-30"]
                and query["outputContentFormat"] == ["markdown"]
            )
            self.jobs[str(len(self.jobs))] = [self.text_of(raw), 0]
            return 202, b"", [("Operation-Location", f"{self.url}/azure/results/{len(self.jobs) - 1}")]
        job = self.jobs[path.rsplit("/", 1)[1]]
        job[1] += 1
        return 200, {"status": "running"} if job[1] < 2 else {
            "status": "succeeded",
            "analyzeResult": {"content": job[0]},
        }

    # ---- Google ----
    def token(self, method, path, query, raw, headers):
        claim = jwt.decode(
            parse_qs(raw.decode())["assertion"][0],
            self.key.public_key(),
            algorithms=["RS256"],
            audience=f"{self.url}/token",
        )
        return 200, {"access_token": "sandbox-google", "expires_in": 3600, "scope": claim["scope"]}

    def sheetsapi(self, method, path, query, raw, headers):
        if headers.get("authorization") != "Bearer sandbox-google":
            return error(401, "bad token")
        if path.endswith(":batchUpdate"):
            for r in json.loads(raw)["requests"]:
                self.sheets.setdefault(r["addSheet"]["properties"]["title"], {})
            return 200, {}
        if "/values/" in path:
            assert method == "PUT" and query["valueInputOption"] == ["RAW"]
            tab, start = re.fullmatch(r"(\w+)!A(\d+)", unquote(path.rsplit("/", 1)[1])).groups()
            for i, row in enumerate(json.loads(raw)["values"]):
                self.sheets[tab][int(start) + i] = row
            return 200, {}
        return 200, {"spreadsheetId": "sheet1", "sheets": [{"properties": {"title": t}} for t in self.sheets]}

    # ---- QuickBooks ----
    def qbtoken(self, method, path, query, raw, headers):
        form = parse_qs(raw.decode())
        if headers.get("authorization") != "Basic " + base64.b64encode(b"client:secret").decode() or form[
            "refresh_token"
        ] != [self.refresh_token]:
            return error(400, "invalid_grant")
        self.refresh_token += "+"  # the old token stops working, as at Intuit
        return 200, {"access_token": "sandbox-qb", "expires_in": 3600, "refresh_token": self.refresh_token}

    def quickbooks(self, method, path, query, raw, headers):
        if headers.get("authorization") != "Bearer sandbox-qb":
            return error(401, "bad token")
        assert path.startswith("v3/company/42/") and query["minorversion"] == ["75"]
        entity = path.rsplit("/", 1)[1]
        if entity == "query":
            name = re.search(r"DisplayName = '(.*)'$", query["query"][0])[1].replace("\\'", "'")
            return 200, {"QueryResponse": {"Vendor": [{"Id": self.vendors[name]}]} if name in self.vendors else {}}
        request = query["requestid"][0]
        assert len(request) <= 50
        if request in self.seen_requests:
            return 200, self.seen_requests[request]
        body = json.loads(raw)
        if entity == "vendor":
            self.vendors[body["DisplayName"]] = str(100 + len(self.vendors))
            reply = {"Vendor": {"Id": self.vendors[body["DisplayName"]]}}
        else:
            assert len(body["DocNumber"]) <= 21 and body["VendorRef"]["value"] in self.vendors.values()
            bill_id = str(500 + len(self.bills))
            self.bills[bill_id] = body
            reply = {"Bill": {"Id": bill_id}}
        self.seen_requests[request] = reply
        return 200, reply

    # ---- Slack ----
    def slack(self, method, path, query, raw, headers):
        if headers.get("authorization") != "Bearer sandbox-slack":
            return 200, {"ok": False, "error": "invalid_auth"}
        self.slack_posts.append(json.loads(raw)["text"])
        return 200, {"ok": True, "ts": str(time.time())}
