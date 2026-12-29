"""Draws the three new invoices that visitors of the demo can send. Run: python -m demo.make_files"""

from pathlib import Path

from scripts.make_test_set import build, classic, draw, modern

NEW = Path(__file__).parent / "new"

if __name__ == "__main__":
    NEW.mkdir(exist_ok=True)
    for name, supplier, layout, t in [
        ("moreau-fm-2026-1240.pdf", "moreau", classic, build("moreau", "FM-2026-1240", "2026-12-18", "2027-01-17", [("Agendas 2027", "15", "11.20", "20"), ("Ramettes papier A4 80 g", "10", "4.90", "20")])),
        ("northwind-nw-89015.pdf", "northwind", modern, build("northwind", "NW-89015", "2026-12-20", "2027-01-03", [("Extra backup space, 200 GB", "2", "12.50", "20"), ("Support hours", "3", "85.00", "20")], wrong_total="346.00")),
        ("delta-ds-0112.pdf", "delta", classic, build("delta", "DS-0112", "2026-12-21", "2027-01-20", [("Panneau de porte gravé", "2", "64.00", "20")])),
    ]:  # fmt: skip
        (NEW / name).write_bytes(draw(t, layout, supplier))
