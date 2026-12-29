"""Clients for the outside services: OCR, Google Sheets, QuickBooks, Slack."""

import base64
import json
import threading
import time
from pathlib import Path

import httpx
import jwt


class ServiceError(Exception):
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


def call(
    client: httpx.Client, method: str, url: str, *, tries: int = 2, ok=(200, 201, 202, 204), **kw
) -> httpx.Response:
    for attempt in range(1, tries + 1):
        try:
            r = client.request(method, url, **kw)
        except httpx.HTTPError as e:
            error = ServiceError(f"no answer ({type(e).__name__})")
        else:
            if r.status_code in ok:
                return r
            error = ServiceError(f"HTTP {r.status_code}: {r.text[:300]}", r.status_code)
            if r.status_code < 500 and r.status_code != 429:
                raise error
        if attempt < tries:
            time.sleep(0.5 * 2 ** (attempt - 1))
    raise error


class Ocr:
    """Turns a scan into text. The provider is chosen in config/pipeline.json."""

    def __init__(self, settings):
        self.s, self.provider = settings, settings.config["ocr"]
        self.http = httpx.Client(timeout=90)

    def read(self, doc) -> str:
        return getattr(self, "_" + self.provider)(doc)

    def _none(self, doc) -> str:
        return ""

    def _mistral(self, doc) -> str:
        data = f"data:{doc.media_type};base64,{base64.b64encode(doc.raw).decode()}"
        kind = "document_url" if doc.kind == "pdf" else "image_url"
        body = {"model": self.s.get("MISTRAL_OCR_MODEL", "mistral-ocr-latest"), "document": {"type": kind, kind: data}}
        url = self.s.get("MISTRAL_URL", "https://api.mistral.ai") + "/v1/ocr"
        r = call(
            self.http, "POST", url, headers={"Authorization": f"Bearer {self.s.get('MISTRAL_API_KEY')}"}, json=body
        )
        return "\n\n".join(p["markdown"] for p in r.json()["pages"])

    def _azure(self, doc) -> str:
        url = (
            self.s.get("AZURE_DI_ENDPOINT").rstrip("/") + "/documentintelligence/documentModels/prebuilt-layout:analyze"
        )
        key = {"Ocp-Apim-Subscription-Key": self.s.get("AZURE_DI_KEY")}
        started = call(
            self.http, "POST", url, params={"api-version": "2024-11-30", "outputContentFormat": "markdown"}, headers=key | {"Content-Type": doc.media_type}, content=doc.raw
        )  # fmt: skip
        where, end = started.headers["operation-location"], time.time() + 90
        while time.time() < end:
            state = call(self.http, "GET", where, headers=key).json()
            if state["status"] == "succeeded":
                return state["analyzeResult"]["content"]
            if state["status"] in ("failed", "canceled"):
                raise ServiceError(
                    f"Azure could not read it: {state.get('error', {}).get('message', 'no reason given')}", 422
                )
            time.sleep(float(self.s.get("AZURE_POLL_SECONDS", "1")))
        raise ServiceError("Azure took longer than 90 seconds")


class Sheets:
    SCOPE = "https://www.googleapis.com/auth/spreadsheets"

    def __init__(self, settings):
        self.account = json.loads(Path(settings.get("GOOGLE_SERVICE_ACCOUNT_FILE")).read_text())
        self.base = f"{settings.get('GOOGLE_SHEETS_URL', 'https://sheets.googleapis.com/v4')}/spreadsheets/{settings.get('GOOGLE_SHEET_ID')}"
        self.http = httpx.Client(timeout=15)
        self.lock, self.token, self.expires, self.ready = threading.Lock(), "", 0.0, False

    def _headers(self) -> dict:
        with self.lock:
            if time.time() > self.expires - 60:
                now = int(time.time())
                claim = {
                    "iss": self.account["client_email"],
                    "scope": self.SCOPE,
                    "aud": self.account["token_uri"],
                    "iat": now,
                    "exp": now + 3600,
                }
                assertion = jwt.encode(claim, self.account["private_key"], algorithm="RS256")
                form = {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion}
                body = call(self.http, "POST", self.account["token_uri"], data=form).json()
                self.token, self.expires = body["access_token"], time.time() + body["expires_in"]
            return {"Authorization": f"Bearer {self.token}"}

    def prepare(self, tabs: dict[str, list]) -> None:
        if self.ready:
            return
        have = call(
            self.http, "GET", self.base, headers=self._headers(), params={"fields": "sheets.properties.title"}
        ).json()
        titles = {s["properties"]["title"] for s in have.get("sheets", [])}
        new = [{"addSheet": {"properties": {"title": t}}} for t in tabs if t not in titles]
        if new:
            call(self.http, "POST", self.base + ":batchUpdate", headers=self._headers(), json={"requests": new})
        for tab, columns in tabs.items():
            self.write(tab, 1, [columns])
        self.ready = True

    def write(self, tab: str, row: int, values: list[list]) -> None:
        """Always the same rows for the same invoice, so writing twice changes nothing. RAW keeps text from running as a formula."""
        cells = f"{tab}!A{row}"
        body = {"range": cells, "majorDimension": "ROWS", "values": values}
        call(
            self.http,
            "PUT",
            f"{self.base}/values/{cells}",
            headers=self._headers(),
            params={"valueInputOption": "RAW"},
            json=body,
        )

    def ping(self) -> None:
        call(self.http, "GET", self.base, headers=self._headers(), params={"fields": "spreadsheetId"})


class QuickBooks:
    MINOR = "75"

    def __init__(self, settings, store):
        self.s, self.store = settings, store
        self.base = f"{settings.get('QUICKBOOKS_URL', 'https://sandbox-quickbooks.api.intuit.com')}/v3/company/{settings.get('QUICKBOOKS_REALM_ID')}"
        self.http = httpx.Client(timeout=20, headers={"Accept": "application/json"})
        self.lock, self.token, self.expires = threading.Lock(), "", 0.0

    def _headers(self) -> dict:
        with self.lock:
            if time.time() > self.expires - 60:
                # Intuit replaces the refresh token from time to time. The newest one has to be kept, or access is lost.
                seed = self.s.get("QUICKBOOKS_REFRESH_TOKEN")
                saved = json.loads(self.store.setting("quickbooks_refresh", "{}"))
                refresh = saved["token"] if saved.get("seed") == seed else seed
                url = self.s.get("QUICKBOOKS_TOKEN_URL", "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer")
                who = (self.s.get("QUICKBOOKS_CLIENT_ID"), self.s.get("QUICKBOOKS_CLIENT_SECRET"))
                body = call(
                    self.http, "POST", url, auth=who, data={"grant_type": "refresh_token", "refresh_token": refresh}
                ).json()
                self.store.set_setting("quickbooks_refresh", json.dumps({"seed": seed, "token": body["refresh_token"]}))
                self.token, self.expires = body["access_token"], time.time() + body["expires_in"]
            return {"Authorization": f"Bearer {self.token}"}

    def _post(self, entity: str, body: dict, request_id: str) -> dict:
        # QuickBooks answers a repeated requestid with the first result instead of creating a second record.
        params = {"minorversion": self.MINOR, "requestid": request_id}
        return call(
            self.http, "POST", f"{self.base}/{entity}", headers=self._headers(), params=params, json=body
        ).json()

    def vendor(self, supplier: dict) -> str:
        if supplier["quickbooks_id"]:
            return supplier["quickbooks_id"]
        name = supplier["name"].replace("\\", "\\\\").replace("'", "\\'")
        query = {"query": f"select Id from Vendor where DisplayName = '{name}'", "minorversion": self.MINOR}
        found = (
            call(self.http, "GET", f"{self.base}/query", headers=self._headers(), params=query)
            .json()["QueryResponse"]
            .get("Vendor", [])
        )
        vendor_id = (
            found[0]["Id"]
            if found
            else self._post("vendor", {"DisplayName": supplier["name"]}, f"vendor-{supplier['key'][:40]}")["Vendor"][
                "Id"
            ]
        )
        self.store.run("UPDATE suppliers SET quickbooks_id=? WHERE id=?", vendor_id, supplier["id"])
        return vendor_id

    def create_bill(self, bill: dict, supplier: dict, request_id: str) -> str:
        return self._post("bill", bill | {"VendorRef": {"value": self.vendor(supplier)}}, request_id)["Bill"]["Id"]


class Slack:
    def __init__(self, settings):
        self.s, self.http = settings, httpx.Client(timeout=10)

    def send(self, text: str) -> None:
        url = self.s.get("SLACK_URL", "https://slack.com") + "/api/chat.postMessage"
        body = {"channel": self.s.get("SLACK_CHANNEL", "#invoices"), "text": text, "unfurl_links": False}
        reply = call(
            self.http, "POST", url, headers={"Authorization": f"Bearer {self.s.get('SLACK_BOT_TOKEN')}"}, json=body
        ).json()
        if not reply.get("ok"):
            raise ServiceError(f"Slack refused: {reply.get('error')}", 401)
