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

    assert wb.sheetnames == ["Overview", "All leads", "Pay stated", "Pay not stated"]
    ws = wb["All leads"]
    header = [cell.value for cell in ws[1]]
    assert header == [c.name for c in COLUMNS]
    titles = [row[0] for row in ws.iter_rows(min_row=2, values_only=True)]
    assert titles == ["Best paid", "Paid", "No pay listed"]

    def cell(row: int, name: str):
        return ws.cell(row=row, column=header.index(name) + 1)

    assert cell(2, "Type").value == "Call for pitches"
    # pay is numeric so Excel can sort and filter it
    assert cell(2, "Min $/hr").value == 80 and cell(2, "Max $/hr").value == 100
    assert cell(2, "Min $/hr").number_format == '"$"#,##0'
    assert cell(4, "Pay as stated").value == "Not stated"
    assert cell(2, "Remote").value == "Remote"
    assert cell(2, "Link check").value == "Not checked"
    assert cell(2, "Found").is_date
    assert cell(2, "Confidence").number_format == "0%"
    link = cell(2, "Link")
    assert link.value == "Open posting"
    assert link.hyperlink is not None and link.hyperlink.target == "https://example.org/b"
    assert cell(2, "Summary (model)").alignment.vertical == "top"
    assert cell(2, "Type").alignment.vertical == "top"

    assert wb["Pay stated"].max_row == 3
    assert wb["Pay not stated"].max_row == 2


def test_links_lose_tracking_params_and_estimates_are_marked(tmp_path: Path) -> None:
    lead = make_lead(
        url="https://example.org/job?id=7&utm_source=newsletter&utm_medium=email",
        pay_stated=True,
        pay_hourly_min=83,
        pay_hourly_max=83,
        pay_estimated=True,
    )
    path = write_workbook([lead], tmp_path / "leads.xlsx")
    ws = load_workbook(path)["All leads"]
    header = [c.value for c in ws[1]]
    link = ws.cell(row=2, column=header.index("Link") + 1)
    assert link.hyperlink is not None and link.hyperlink.target == "https://example.org/job?id=7"
    assert ws.cell(row=2, column=header.index("Max $/hr") + 1).number_format == '"~$"#,##0'


def test_empty_workbook_still_has_headers(tmp_path: Path) -> None:
    path = write_workbook([], tmp_path / "empty.xlsx")
    ws = load_workbook(path)["All leads"]
    assert ws.cell(row=1, column=1).value == "Title"
    assert ws.cell(row=2, column=1).value == "No leads in this sheet for this run."
