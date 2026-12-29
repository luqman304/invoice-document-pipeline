"""The public demo: private copies, new invoices with one click, and what the simple reader can and cannot do."""

import json
import re

import pytest
from fastapi.testclient import TestClient

from demo.live import NEW, create
from demo.simple_reader import read
from tests.conftest import SET, TRUTH


@pytest.fixture(scope="module")
def demo(tmp_path_factory):
    rooms, prepare = create(tmp_path_factory.mktemp("demo"), "http://testserver", most=2, patience=0)
    before = TestClient(rooms)
    assert before.get("/demo/health").json() == {"status": "starting"} and "still starting" in before.post("/demo/start", data={"as": "staff"}).text
    prepare()
    yield rooms
    for token in list(rooms.rooms):
        rooms._close(token)


def enter(rooms):
    c = TestClient(rooms)
    page = c.post("/demo/start", data={"as": "staff"})
    assert "To check (9)" in page.text, page.text[:300]
    return c


def work(rooms):
    for room in rooms.rooms.values():
        room.tick()


def test_two_visitors_and_a_new_invoice(demo):
    assert "Open the demo" in TestClient(demo).get("/documents").text  # no copy yet: the start page
    one, two = enter(demo), enter(demo)
    third = TestClient(demo)
    assert "All places in the demo are taken" in third.post("/demo/start", data={"as": "staff"}).text

    # one invoice passes, one has a wrong total, one supplier is unknown
    store, app = [r.app.state.store for r in demo.rooms.values()], list(demo.rooms.values())[0].app
    for name in ("moreau-fm-2026-1240.pdf", "northwind-nw-89015.pdf", "delta-ds-0112.pdf"):
        app.state.pipe.receive("email", name, name, (NEW / name).read_bytes())
    work(demo)
    new = store[0].rows("SELECT * FROM documents WHERE source='email' ORDER BY id")
    assert [d["status"] for d in new] == ["approved", "review", "review"]
    assert [[f["code"] for f in json.loads(d["flags"])] for d in new[1:]] == [["total_mismatch"], ["unknown_supplier"]]
    seen = one.get("/demo/outside").text
    assert "FM-2026-1240" in seen and "northwind-nw-89015.pdf</b> needs a check" in seen
    assert "FM-2026-1240" not in two.get("/demo/outside").text and "To check (9)" in two.get("/").text

    # approving in the browser reaches the stand-in for QuickBooks
    page = one.get(f"/documents/{new[2]['id']}").text.split("/approve ")[1].split("</form>")[0]
    form = {k: v for k, v in re.findall(r"<input[^>]*name=(\w+)[^>]*value='([^']*)'", page)} | {"document_type": "invoice", "add_supplier": "1"}
    form |= dict(re.findall(r"name=(token) value=(\w+)", page))
    assert one.post(f"/documents/{new[2]['id']}/approve", data=form).status_code == 200
    work(demo)
    assert "DS-0112" in one.get("/demo/outside").text


def test_what_the_simple_reader_reads():
    typed = [n for n, t in TRUTH.items() if t["type"] in ("clean PDF", "problem", "not an invoice") and t.get("printed")]
    assert len(typed) >= 15
    for name in typed:
        got, printed = read((SET / name).read_bytes()), TRUTH[name]["printed"]
        assert {k: got[k] for k in printed if k != "unreadable_fields"} == {k: v for k, v in printed.items() if k != "unreadable_fields"}, name


def test_what_it_cannot_read_is_named():
    photo = read((SET / "12-brightside-phone-photo.jpg").read_bytes())
    assert "total_gross" in photo["unreadable_fields"] and not photo["total_gross"]
