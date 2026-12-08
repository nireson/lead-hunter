from __future__ import annotations

from datetime import date
from pathlib import Path

from openpyxl import load_workbook

from conftest import make_lead
from leadhunter.export import COLUMNS, write_workbook
from leadhunter.models import LeadType


def test_workbook_layout_and_ordering(tmp_path: Path) -> None:
    leads = [
        make_lead(title="No pay listed", url="https://example.org/a"),
        make_lead(
            title="Best paid",
            url="https://example.org/b",
            pay_stated=True,
            pay_hourly_min=80,
            pay_hourly_max=100,
            lead_type=LeadType.CALL_FOR_PITCHES,
        ),
        make_lead(title="Paid", url="https://example.org/c", pay_stated=True, pay_hourly_max=55),
    ]
    path = write_workbook(leads, tmp_path / "out" / "leads.xlsx", generated=date(2026, 11, 20))
    wb = load_workbook(path)

    assert wb.sheetnames == ["All leads", "Pay stated", "Pay not stated", "Summary"]
    ws = wb["All leads"]
    header = [cell.value for cell in ws[1]]
    assert header == [name for name, _, _ in COLUMNS]
    titles = [row[0] for row in ws.iter_rows(min_row=2, values_only=True)]
    assert titles == ["Best paid", "Paid", "No pay listed"]

    best = {name: ws.cell(row=2, column=i).value for i, (name, _, _) in enumerate(COLUMNS, 1)}
    assert best["Type"] == "Call for pitches"
    assert best["$/hr (est.)"] == "$80-100"
    link = ws.cell(row=2, column=header.index("Link") + 1)
    assert link.hyperlink is not None and link.hyperlink.target == "https://example.org/b"

    assert wb["Pay stated"].max_row == 3
    assert wb["Pay not stated"].max_row == 2
    summary = [row for row in wb["Summary"].iter_rows(values_only=True)]
    assert ("Leads", 3) in summary
    assert ("Pay stated", 2) in summary
