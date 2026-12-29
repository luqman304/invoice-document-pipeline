"""Starts the whole service on this computer with stand-ins for every account, and loads the sample documents.

Run: python -m sandbox.run     Then open http://127.0.0.1:8010 and sign in with any name and the password "sandbox-admin".
"""

import os
import tempfile
from pathlib import Path

import uvicorn

from invoices import settings
from invoices.app import create_app

from .vendors import SET, Vendors


def main() -> None:
    v, tmp = Vendors(), Path(tempfile.mkdtemp(prefix="invoices-"))
    port = int(os.environ.get("PORT", "8010"))
    env = v.env(tmp) | {"PUBLIC_URL": f"http://127.0.0.1:{port}"}
    app = create_app(settings.load(env))
    if not os.environ.get("EMPTY"):
        for name in v.truth:
            app.state.pipe.receive("sample", name, name, (SET / name).read_bytes())
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
