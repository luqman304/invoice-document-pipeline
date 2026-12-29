"""Checks the measuring tool itself. The stand-in AI reads perfectly unless told otherwise."""

from scripts.accuracy import measure, report

from .conftest import SET


def test_perfect_and_imperfect_reading(system):
    text = report(measure(system.pipe.s, SET))
    assert (
        "| clean PDF | 100.0%" in text
        and "| not an invoice | 100.0% (1/1) |" in text
        and "21-corrupted.pdf: not opened" in text
    )
    system.v.override = {"fields": {"total_gross": "1.00", "supplier_name": "PAPETERIE MOREAU S.A.R.L."}}
    run = measure(system.pipe.s, SET)
    first = dict(run["documents"][0]["results"])
    assert not first["total_gross"] and first["supplier_name"] and first["total_net"]
    system.v.override = {"stop": "refusal"}
    assert "| clean PDF | 0.0%" in report(measure(system.pipe.s, SET))
