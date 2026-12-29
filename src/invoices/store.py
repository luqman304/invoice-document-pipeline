"""SQLite record of every document, decision, correction and outgoing write."""

import json
import re
import sqlite3
import time
import unicodedata
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
  id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, source_id TEXT NOT NULL, link TEXT DEFAULT '', filename TEXT NOT NULL,
  kind TEXT DEFAULT '', sha256 TEXT NOT NULL, pages INTEGER DEFAULT 0, received_at TEXT NOT NULL, finished_at TEXT, decided_at TEXT,
  status TEXT NOT NULL DEFAULT 'received', extracted TEXT DEFAULT '', data TEXT DEFAULT '', flags TEXT NOT NULL DEFAULT '[]',
  ocr TEXT DEFAULT '', model TEXT DEFAULT '', tokens_in INTEGER DEFAULT 0, tokens_out INTEGER DEFAULT 0,
  decided_by TEXT DEFAULT '', review_seconds REAL DEFAULT 0, reject_reason TEXT DEFAULT '', attempts INTEGER DEFAULT 0, next_at REAL DEFAULT 0,
  UNIQUE (source, source_id)
);
CREATE TABLE IF NOT EXISTS approved (
  n INTEGER PRIMARY KEY AUTOINCREMENT, document INTEGER UNIQUE NOT NULL, supplier_key TEXT NOT NULL, number_key TEXT NOT NULL,
  first_line INTEGER NOT NULL, lines INTEGER NOT NULL, quickbooks_id TEXT DEFAULT '', UNIQUE (supplier_key, number_key)
);
CREATE TABLE IF NOT EXISTS suppliers (
  id INTEGER PRIMARY KEY, name TEXT NOT NULL, aliases TEXT NOT NULL DEFAULT '[]', vat_number TEXT DEFAULT '', iban TEXT DEFAULT '',
  account_id TEXT DEFAULT '', bc_vendor TEXT DEFAULT '', quickbooks_id TEXT DEFAULT '', key TEXT UNIQUE NOT NULL
);
CREATE TABLE IF NOT EXISTS corrections (
  id INTEGER PRIMARY KEY, document INTEGER NOT NULL, field TEXT NOT NULL, before TEXT, after TEXT, at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS log (id INTEGER PRIMARY KEY, at TEXT NOT NULL, document INTEGER, step TEXT NOT NULL, detail TEXT DEFAULT '', error TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY, dedupe TEXT UNIQUE NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'waiting',
  attempts INTEGER DEFAULT 0, next_at REAL NOT NULL, error TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def key_of(text: str) -> str:
    """Compares names and numbers without accents, case, spaces or punctuation."""
    flat = unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Z0-9]", "", flat.upper())


class Store:
    def __init__(self, folder: Path, suppliers: list):
        self.path = folder / "invoices.db"
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(SCHEMA)
        for s in suppliers:
            self.add_supplier(s)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            yield db
        finally:
            db.close()

    @contextmanager
    def transaction(self):
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

    def rows(self, sql: str, *args) -> list[dict]:
        with self.connect() as db:
            return [dict(r) for r in db.execute(sql, args)]

    def one(self, sql: str, *args) -> dict | None:
        found = self.rows(sql, *args)
        return found[0] if found else None

    def run(self, sql: str, *args) -> int:
        with self.connect() as db:
            return db.execute(sql, args).rowcount

    def log(self, document: int | None, step: str, detail="", error: str = "") -> None:
        text = detail if isinstance(detail, str) else json.dumps(detail, ensure_ascii=False)
        self.run(
            "INSERT INTO log (at, document, step, detail, error) VALUES (?,?,?,?,?)",
            now_iso(),
            document,
            step,
            text,
            error,
        )

    def enqueue(self, dedupe: str, kind: str, payload: dict, db=None) -> None:
        sql = "INSERT INTO outbox (dedupe, kind, payload, next_at) VALUES (?,?,?,?) ON CONFLICT(dedupe) DO NOTHING"
        args = (dedupe, kind, json.dumps(payload, ensure_ascii=False), time.time())
        db.execute(sql, args) if db else self.run(sql, *args)

    def setting(self, key: str, default: str = "") -> str:
        row = self.one("SELECT value FROM settings WHERE key=?", key)
        return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        self.run("INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", key, value)

    # ---- suppliers ----
    def add_supplier(self, s: dict) -> None:
        self.run(
            "INSERT OR IGNORE INTO suppliers (name, aliases, vat_number, iban, account_id, bc_vendor, key) VALUES (?,?,?,?,?,?,?)",
            s["name"], json.dumps(s.get("aliases", [])), key_of(s.get("vat_number")), key_of(s.get("iban")), s.get("account_id", ""), s.get("bc_vendor", ""), key_of(s["name"]),
        )  # fmt: skip

    def find_supplier(self, name: str, vat_number: str) -> dict | None:
        """The tax number decides when there is one. A matching name with another tax number is not a match."""
        vat, wanted = key_of(vat_number), key_of(name)
        everyone = self.rows("SELECT * FROM suppliers")
        if vat:
            by_vat = next((s for s in everyone if s["vat_number"] == vat), None)
            if by_vat:
                return by_vat
        for s in everyone:
            if (
                wanted
                and wanted in [s["key"], *(key_of(a) for a in json.loads(s["aliases"]))]
                and not (vat and s["vat_number"])
            ):
                return s
        return None
