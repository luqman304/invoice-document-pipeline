"""Settings from config/ plus accounts and addresses from the environment."""

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
REQUIRED = [
    "PUBLIC_URL",
    "ADMIN_PASSWORD",
    "INTAKE_KEY",
    "ANTHROPIC_API_KEY",
    "GOOGLE_SERVICE_ACCOUNT_FILE",
    "GOOGLE_SHEET_ID",
    "SLACK_BOT_TOKEN",
]
OCR_KEYS = {"mistral": ["MISTRAL_API_KEY"], "azure": ["AZURE_DI_ENDPOINT", "AZURE_DI_KEY"], "none": []}
QUICKBOOKS_KEYS = ["QUICKBOOKS_CLIENT_ID", "QUICKBOOKS_CLIENT_SECRET", "QUICKBOOKS_REFRESH_TOKEN"]


def read_env_file(path: Path) -> dict:
    if not path.exists():
        return {}
    lines = (x for x in path.read_text().splitlines() if "=" in x and not x.lstrip().startswith("#"))
    pairs = (x.split("=", 1) for x in lines)
    return {k.strip(): v.strip().strip("'\"") for k, v in pairs if v.strip()}


@dataclass
class Settings:
    env: dict
    config: dict
    suppliers: list
    data_dir: Path
    tz: ZoneInfo = field(init=False)

    def __post_init__(self):
        self.tz = ZoneInfo(self.config["timezone"])
        self.files = self.data_dir / "originals"
        self.files.mkdir(parents=True, exist_ok=True)

    def get(self, name: str, default: str = "") -> str:
        return self.env.get(name) or default

    @property
    def quickbooks_on(self) -> bool:
        return bool(self.get("QUICKBOOKS_REALM_ID"))

    def missing(self) -> list[str]:
        needed = REQUIRED + OCR_KEYS[self.config["ocr"]] + (QUICKBOOKS_KEYS if self.quickbooks_on else [])
        return [k for k in needed if not self.get(k)]


def load(env: dict | None = None) -> Settings:
    env = {**read_env_file(ROOT / ".env"), **os.environ} if env is None else env
    config = json.loads((ROOT / "config" / "pipeline.json").read_text())
    config["ocr"] = env.get("OCR") or config["ocr"]
    config["model"] = env.get("MODEL") or config["model"]
    if config["ocr"] not in OCR_KEYS:
        raise SystemExit(f"ocr must be one of {', '.join(OCR_KEYS)}")
    suppliers = json.loads((ROOT / "config" / "suppliers.json").read_text())
    return Settings(env, config, suppliers, Path(env.get("DATA_DIR") or ROOT / "data"))
