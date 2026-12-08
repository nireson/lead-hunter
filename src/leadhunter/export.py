"""Write leads to a formatted Excel workbook."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from datetime import date
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from leadhunter.models import Lead

HEADER_FILL = PatternFill(start_color="1F3A5F", end_color="1F3A5F", fill_type="solid")
HEADER_FONT = Font(color="FFFFFF", bold=True)
LINK_FONT = Font(color="0563C1", underline="single")
WRAP = Alignment(wrap_text=True, vertical="top")


def _pay_range(lead: Lead) -> str:
    low, high = lead.pay_hourly_min, lead.pay_hourly_max
    if low is None and high is None:
        return ""
    if low is None or high is None or round(low) == round(high):
        return f"${round(high if high is not None else low or 0)}"
    return f"${round(low)}-{round(high)}"


Column = tuple[str, int, Callable[[Lead], object]]

COLUMNS: list[Column] = [
    ("Title", 38, lambda lead: lead.title),
    ("Organization", 24, lambda lead: lead.organization),
    ("Type", 14, lambda lead: lead.lead_type.label),
    ("Pay (as stated)", 26, lambda lead: lead.pay_text or ""),
    ("$/hr (est.)", 11, _pay_range),
    ("Remote", 10, lambda lead: lead.remote.value),
    ("Deadline", 12, lambda lead: lead.deadline.isoformat() if lead.deadline else ""),
    ("Summary", 60, lambda lead: lead.summary),
    ("Link", 40, lambda lead: lead.best_url),
    ("Link check", 14, lambda lead: lead.link_status.value.replace("_", " ")),
    ("Source", 26, lambda lead: lead.source),
    ("Posted", 12, lambda lead: lead.posted_on.isoformat() if lead.posted_on else ""),
    ("Found", 12, lambda lead: lead.found_on.isoformat()),
    ("Confidence", 11, lambda lead: round(lead.confidence, 2)),
    ("Tags", 24, lambda lead: ", ".join(lead.tags)),
    ("Why it matched", 48, lambda lead: lead.match_reason or ""),
]
LINK_COLUMN = next(i for i, c in enumerate(COLUMNS, 1) if c[0] == "Link")
WRAPPED = {"Summary", "Why it matched", "Pay (as stated)"}


def sort_key(lead: Lead) -> tuple[int, float, float]:
    rate = lead.pay_hourly_max or lead.pay_hourly_min or 0.0
    return (0 if lead.pay_stated else 1, -rate, -lead.confidence)


def write_workbook(
    leads: list[Lead], path: Path, *, title: str = "Leads", generated: date | None = None
) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(leads, key=sort_key)

    wb = Workbook()
    ws_all = wb.active
    assert ws_all is not None
    ws_all.title = "All leads"
    _write_leads(ws_all, ordered)
    _write_leads(wb.create_sheet("Pay stated"), [lead for lead in ordered if lead.pay_stated])
    _write_leads(
        wb.create_sheet("Pay not stated"), [lead for lead in ordered if not lead.pay_stated]
    )
    _write_summary(wb.create_sheet("Summary"), ordered, title, generated or date.today())

    wb.save(path)
    return path


def _write_leads(ws: Worksheet, leads: list[Lead]) -> None:
    for col, (name, width, _) in enumerate(COLUMNS, 1):
        cell = ws.cell(row=1, column=col, value=name)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.freeze_panes = "B2"
    ws.auto_filter.ref = f"A1:{get_column_letter(len(COLUMNS))}{max(len(leads) + 1, 1)}"

    for row, lead in enumerate(leads, 2):
        for col, (name, _, getter) in enumerate(COLUMNS, 1):
            cell = ws.cell(row=row, column=col, value=getter(lead))
            if name in WRAPPED:
                cell.alignment = WRAP
        link_cell = ws.cell(row=row, column=LINK_COLUMN)
        link_cell.hyperlink = lead.best_url
        link_cell.font = LINK_FONT


def _write_summary(ws: Worksheet, leads: list[Lead], title: str, generated: date) -> None:
    bold = Font(bold=True)
    ws["A1"] = title
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"] = f"Generated {generated.isoformat()}"
    ws["A3"] = "Leads"
    ws["B3"] = len(leads)
    ws["A4"] = "Pay stated"
    ws["B4"] = sum(1 for lead in leads if lead.pay_stated)

    row = 6
    for heading, counts in (
        ("By type", Counter(lead.lead_type.label for lead in leads)),
        ("By source", Counter(lead.source for lead in leads)),
        ("Top organizations", Counter(lead.organization for lead in leads)),
    ):
        ws.cell(row=row, column=1, value=heading).font = bold
        row += 1
        for name, count in counts.most_common(15):
            ws.cell(row=row, column=1, value=name)
            ws.cell(row=row, column=2, value=count)
            row += 1
        row += 1

    ws.column_dimensions["A"].width = 40
    ws.column_dimensions["B"].width = 10
