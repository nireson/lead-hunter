"""Write leads to a formatted Excel workbook.

Sheets, in order:

* Overview: the criteria the run used, the funnel from collected to kept,
  per-source counts and any problems. Opens first.
* All leads / Pay stated / Pay not stated: one row per lead, sorted so stated,
  higher pay comes first. Pay and dates are real numbers and dates, so Excel's
  sort and number filters work on them.
* Filtered out: everything the run dropped, with the stage and the reason.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar

from openpyxl import Workbook
from openpyxl.formatting.rule import DataBarRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

from leadhunter.duedates import days_left
from leadhunter.filters import strip_tracking
from leadhunter.models import Lead, LeadType, LinkStatus, Rejection, RunSummary
from leadhunter.scrub import scrub_contacts

# Pay notes that mean "this is a total, not a rate": shown grey like 'Not stated'.
TOTAL_ONLY_NOTES = ("award or contract value", "project budget; no hourly rate")
# Remote/onsite doesn't apply to an award or a bid, so the cell shows a dash, not Unknown.
NO_REMOTE_TYPES = (LeadType.GRANT, LeadType.RFP)
DUE_SOON_DAYS = 7

if TYPE_CHECKING:
    from leadhunter.config import AppConfig

NAVY = "1F3A5F"
HEADER_FILL = PatternFill(start_color=NAVY, end_color=NAVY, fill_type="solid")
HEADER_FONT = Font(color="FFFFFF", bold=True)
HEADER_ALIGN = Alignment(vertical="center", wrap_text=True)
BAND_FILL = PatternFill(start_color="F3F6FA", end_color="F3F6FA", fill_type="solid")
SECTION_FILL = PatternFill(start_color="DCE6F1", end_color="DCE6F1", fill_type="solid")
LINK_FONT = Font(color="0563C1", underline="single")
# Greys stay at 4.5:1 or better on white and on the band fill.
MUTED_FONT = Font(color="5B6472", italic=True)
REPEAT_FONT = Font(color="6B7280")
LEFT_TOP = Alignment(vertical="top", horizontal="left")
LEFT_TOP_WRAP = Alignment(vertical="top", horizontal="left", wrap_text=True)
TOP = Alignment(vertical="top")
TOP_WRAP = Alignment(vertical="top", wrap_text=True)
TOP_RIGHT = Alignment(vertical="top", horizontal="right")
RULE = Border(bottom=Side(style="thin", color="D0D7E2"))

# Text colors keep at least 4.5:1 contrast on their fills. OK gets colored text and
# no fill, so the exceptions are what stand out in a long column.
STATUS_STYLE = {
    LinkStatus.OK: (None, "2E5E1F"),
    LinkStatus.UNVERIFIED: ("FFF2CC", "6B4E00"),
    LinkStatus.ROBOTS: ("FFF2CC", "6B4E00"),
    LinkStatus.NOT_CHECKED: ("EDEDED", "404040"),
}

MONEY = '"$"#,##0'
MONEY_EST = '"~$"#,##0'
DATE = "yyyy-mm-dd"
DUE = "mmm d, yyyy"
DAYS = '[=0]"today";[=1]"1 day";0" days"'
PERCENT = "0%"
SIGNED = '+#,##0;-#,##0;""'


@dataclass
class Column:
    name: str
    width: int
    get: Callable[[Lead], object]
    kind: str = "text"  # text, wrap, money, date, due, days, percent, link, status


def _hourly(value: float | None) -> float | None:
    return None if value is None else round(value)


# Ordered by what a reader decides on: what and who, when it is due, why it fits, where
# to click, then pay and detail. Summary is long, so it goes last.
# Columns marked (model) hold text the language model wrote from the notice.
WHY_COLUMN = "Why it fits (model)"
COLUMNS: list[Column] = [
    Column("Title", 36, lambda lead: lead.title, "wrap"),
    Column("Organization", 22, lambda lead: lead.organization, "wrap"),
    Column("Due", 13, lambda lead: lead.deadline, "due"),
    Column("Days left", 9, lambda lead: lead.deadline, "days"),
    Column("Type", 12, lambda lead: lead.lead_type.label),
    Column(WHY_COLUMN, 44, lambda lead: lead.match_reason or "", "wrap"),
    Column("Link", 13, lambda lead: "Open posting", "link"),
    Column("Link check", 18, lambda lead: lead.link_status.label, "status"),
    Column("Min $/hr", 10, lambda lead: _hourly(lead.pay_hourly_min), "money"),
    Column("Max $/hr", 10, lambda lead: _hourly(lead.pay_hourly_max), "money"),
    Column("Pay as stated", 28, lambda lead: lead.pay_text, "wrap"),
    Column("How $/hr was figured", 24, lambda lead: lead.pay_basis, "wrap"),
    Column(
        "Remote",
        9,
        lambda lead: "\u2014" if lead.lead_type in NO_REMOTE_TYPES else lead.remote.label,
    ),
    Column("Source", 22, lambda lead: lead.source, "wrap"),
    Column("Posted", 11, lambda lead: lead.posted_on, "date"),
    Column("Confidence", 12, lambda lead: lead.confidence, "percent"),
    Column("Tags", 20, lambda lead: ", ".join(lead.tags), "wrap"),
    Column("Found", 11, lambda lead: lead.found_on, "date"),
    Column("Summary (model)", 60, lambda lead: lead.summary, "wrap"),
]
# Columns that are always empty on the 'Pay not stated' sheet.
PAY_COLUMNS = ("Min $/hr", "Max $/hr", "Pay as stated", "How $/hr was figured")
TAB_COLORS = {"Overview": NAVY, "Filtered out": "9CA3AF"}
LEADS_TAB = "2E7D32"
MAX_LINES = 4  # a wrapped cell shows at most this many lines before the row stops growing


@dataclass
class RunInfo:
    """Context for the Overview and Filtered out sheets."""

    config: AppConfig | None = None
    summary: RunSummary | None = None
    rejected: list[Rejection] | None = None
    generated: datetime | date | None = None
    model_label: str | None = None  # overrides the config's model name (the demo replays)


NO_DEADLINE = date.max.toordinal()
SORT_NOTE = "Order: hourly rates, then bids, awards and budgets by deadline, then pay not stated."


def sort_key(lead: Lead) -> tuple[int, float, float, float]:
    """Real hourly rates first, then totals by deadline and size, then unknown pay.

    An estimated rate that looks too high to be real ('unusually high, check the
    post') sorts after the real rates instead of topping the sheet.
    """
    rate = lead.pay_hourly_max or lead.pay_hourly_min
    due = float(lead.deadline.toordinal() if lead.deadline else NO_DEADLINE)
    if rate is not None and not lead.pay_outlier:
        return (0, -rate, 0.0, -lead.confidence)
    if lead.pay_amount is not None:
        return (1, due, -lead.pay_amount, -lead.confidence)
    if rate is not None:
        return (2, -rate, 0.0, -lead.confidence)
    if lead.pay_stated:
        return (3, due, 0.0, -lead.confidence)
    return (4, due, 0.0, -lead.confidence)


def write_workbook(
    leads: list[Lead],
    path: Path,
    *,
    title: str | None = None,
    generated: date | datetime | None = None,
    info: RunInfo | None = None,
) -> Path:
    info = info or RunInfo()
    if generated is not None:
        info.generated = generated
    title = title or (info.config.profile.name if info.config else "Leads")
    path.parent.mkdir(parents=True, exist_ok=True)
    # Real feeds carry control characters (NYC's data has \x1a where a curly quote
    # was) that Excel files can't hold. Clean every text field before writing.
    leads = [_clean_model(lead) for lead in leads]
    if info.rejected is not None:
        info.rejected = [_clean_model(item) for item in info.rejected]
    if info.summary is not None:
        info.summary.errors = [_clean_text(e) for e in info.summary.errors]
    ordered = sorted(leads, key=sort_key)

    wb = Workbook()
    overview = wb.active
    assert overview is not None
    overview.title = "Overview"
    _write_overview(overview, ordered, title, info)
    today = _as_date(info.generated)
    _write_leads(wb.create_sheet("All leads"), ordered, today=today)
    _write_leads(
        wb.create_sheet("Pay stated"), [lead for lead in ordered if lead.pay_stated], today=today
    )
    _write_leads(
        wb.create_sheet("Pay not stated"),
        [lead for lead in ordered if not lead.pay_stated],
        hide=PAY_COLUMNS,
        today=today,
    )
    if info.rejected is not None:
        _write_rejected(wb.create_sheet("Filtered out"), info.rejected)
    for ws in wb.worksheets:
        _print_setup(ws, repeat_header=ws.title != "Overview")
        ws.sheet_properties.tabColor = TAB_COLORS.get(ws.title, LEADS_TAB)
    wb.active = 0
    wb.save(path)
    return path


_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_ModelT = TypeVar("_ModelT", Lead, Rejection)


def _clean_text(value: str) -> str:
    return _ILLEGAL.sub(lambda m: "'" if m.group(0) == "\x1a" else "", value)


def _clean_model(item: _ModelT) -> _ModelT:
    update = {
        name: _clean_text(value)
        for name, value in item.__dict__.items()
        if isinstance(value, str) and _ILLEGAL.search(value)
    }
    return item.model_copy(update=update) if update else item


# --- lead sheets ----------------------------------------------------------------


def _as_date(value: date | datetime | None) -> date:
    if isinstance(value, datetime):
        return value.date()
    return value or datetime.now(UTC).date()


# Orange, not the amber used for 'Unverified' link checks, so the two don't read as one.
DUE_SOON_FILL = PatternFill(start_color="FFE0B2", end_color="FFE0B2", fill_type="solid")
DUE_SOON_FONT = Font(color="7C2D12", bold=True)


def _print_setup(ws: Worksheet, *, repeat_header: bool) -> None:
    """Landscape, one page wide, header row repeated: prints like a report."""
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    if repeat_header:
        ws.print_title_rows = "1:1"


def _header(ws: Worksheet, names: list[tuple[str, int]]) -> None:
    for col, (name, width) in enumerate(names, 1):
        cell = ws.cell(row=1, column=col, value=name)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = HEADER_ALIGN
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.row_dimensions[1].height = 30


def _write_leads(
    ws: Worksheet, leads: list[Lead], hide: tuple[str, ...] = (), *, today: date | None = None
) -> None:
    today = today or datetime.now(UTC).date()
    _header(ws, [(c.name, c.width) for c in COLUMNS])
    if leads and not any(lead.deadline for lead in leads):
        hide = (*hide, "Due", "Days left")
    for col, column in enumerate(COLUMNS, 1):
        if column.name in hide:
            ws.column_dimensions[get_column_letter(col)].hidden = True
    ws.freeze_panes = "B2"
    last_col = get_column_letter(len(COLUMNS))
    ws.auto_filter.ref = f"A1:{last_col}{max(len(leads) + 1, 2)}"

    if not leads:
        cell = ws.cell(row=2, column=1, value="No leads in this sheet for this run.")
        cell.font = MUTED_FONT
        return

    for row, lead in enumerate(leads, 2):
        banded = row % 2 == 1
        for col, column in enumerate(COLUMNS, 1):
            value = column.get(lead)
            if isinstance(value, str):
                value = scrub_contacts(value)  # a last guard: sources scrub already
            elif column.kind == "days":
                value = days_left(lead.deadline, today)
            cell = ws.cell(row=row, column=col, value=value)  # type: ignore[arg-type]
            cell.alignment = TOP
            cell.border = RULE
            if banded:
                cell.fill = BAND_FILL
            if column.kind == "wrap":
                cell.alignment = TOP_WRAP
            elif column.kind == "money":
                cell.number_format = MONEY_EST if lead.pay_estimated else MONEY
                cell.alignment = TOP_RIGHT
                if column.name == "Max $/hr" and lead.pay_hourly_max == lead.pay_hourly_min:
                    cell.font = REPEAT_FONT  # a single amount: Max just repeats Min
            elif column.kind == "date":
                cell.number_format = DATE
            elif column.kind in ("due", "days"):
                cell.number_format = DUE if column.kind == "due" else DAYS
                if column.kind == "days":
                    cell.alignment = TOP_RIGHT
                if _due_soon(lead, today):
                    cell.fill = DUE_SOON_FILL
                    cell.font = DUE_SOON_FONT
            elif column.kind == "percent":
                cell.number_format = PERCENT
                cell.alignment = TOP_RIGHT
            elif column.kind == "link":
                cell.hyperlink = strip_tracking(lead.best_url)
                cell.font = LINK_FONT
            elif column.kind == "status":
                fill, color = STATUS_STYLE[lead.link_status]
                if fill:
                    cell.fill = PatternFill(start_color=fill, end_color=fill, fill_type="solid")
                cell.font = Font(color=color, bold=lead.link_status is not LinkStatus.OK)
            if column.name == "Pay as stated" and not lead.pay_text:
                cell.value = "Not stated"
                cell.font = MUTED_FONT
            elif column.name == "How $/hr was figured" and (lead.pay_basis or "").startswith(
                TOTAL_ONLY_NOTES
            ):
                cell.font = MUTED_FONT
            elif column.name == "Remote" and lead.lead_type in NO_REMOTE_TYPES:
                cell.font = REPEAT_FONT
        ws.row_dimensions[row].height = _row_height(lead, hide)


def _due_soon(lead: Lead, today: date) -> bool:
    return lead.deadline is not None and today <= lead.deadline <= today + timedelta(
        days=DUE_SOON_DAYS
    )


def _row_height(lead: Lead, hide: tuple[str, ...]) -> float:
    """Fit wrapped text, so the sheet opens readable in apps that don't auto-size rows."""
    cells = [
        (str(column.get(lead) or ""), column.width)
        for column in COLUMNS
        if column.kind == "wrap" and column.name not in hide
    ]
    return _fit_height(cells)


def _fit_height(cells: list[tuple[str, int]]) -> float:
    """Row height in points for wrapped (text, column width) cells, capped at MAX_LINES."""
    lines = 1
    for text, width in cells:
        # About 1.1 characters per unit of column width in Calibri 11.
        needed = sum(max(1, math.ceil(len(part) / (width * 1.1))) for part in text.split("\n"))
        lines = max(lines, min(needed, MAX_LINES))
    return 15.0 * lines + 4


# --- overview -------------------------------------------------------------------


class _Sheet:
    """Tiny helper for writing label/value blocks top to bottom."""

    def __init__(self, ws: Worksheet) -> None:
        self.ws = ws
        self.row = 1

    def section(self, title: str, *headers: str) -> None:
        self.row += 1
        # Every band spans the same five columns, whatever the block's own width.
        labels = (title, *headers)
        for col in range(1, OVERVIEW_COLUMNS + 1):
            text = labels[col - 1] if col <= len(labels) else None
            cell = self.ws.cell(row=self.row, column=col, value=text)
            cell.font = Font(bold=True, color=NAVY)
            cell.fill = SECTION_FILL
        self.row += 1

    def line(self, *values: object, muted: bool = False) -> None:
        for col, value in enumerate(values, 1):
            cell = self.ws.cell(row=self.row, column=col, value=value)  # type: ignore[arg-type]
            # Labels (A) and notes (D) wrap; numbers sit left, next to their labels.
            cell.alignment = LEFT_TOP_WRAP if col in (1, 4) else LEFT_TOP
            if muted:
                cell.font = MUTED_FONT
        self.row += 1


OVERVIEW_COLUMNS = 5


def _write_overview(ws: Worksheet, leads: list[Lead], title: str, info: RunInfo) -> None:
    ws.column_dimensions["A"].width = 46
    ws.column_dimensions["B"].width = 24
    ws.column_dimensions["C"].width = 28
    ws.column_dimensions["D"].width = 34
    ws.column_dimensions["E"].width = 12
    ws.sheet_view.showGridLines = False

    out = _Sheet(ws)
    ws["A1"] = title
    ws["A1"].font = Font(bold=True, size=16, color=NAVY)
    out.row = 2
    generated = info.generated or datetime.now(UTC)
    stamp = (
        generated.strftime("%Y-%m-%d %H:%M UTC")
        if isinstance(generated, datetime)
        else generated.isoformat()
    )
    pay_stated = sum(1 for lead in leads if lead.pay_stated)
    out.line(
        f"Generated {stamp}. {len(leads)} lead{'s' if len(leads) != 1 else ''}, "
        f"{pay_stated} with stated pay. See the 'All leads' sheet.",
        muted=True,
    )
    ws["A2"].alignment = TOP  # one line that spills across, not a wrapped block

    if leads:
        # The first thing a reader wants: a few leads, before the run statistics.
        top = leads[:TOP_LEADS]
        show_due = any(lead.deadline for lead in top)
        # Bids and grants rarely state a rate: show where each came from instead of a
        # column of "Not stated". Type last: it is short.
        show_pay = any(lead.pay_stated for lead in top)
        third = "Pay" if show_pay else "Source"
        out.section("Top leads", "Organization", third, "Due" if show_due else "", "Type")
        today = _as_date(info.generated)
        for lead in top:
            values: list[object] = [
                lead.title,
                lead.organization,
                _pay_summary(lead) if show_pay else lead.source,
                due_label(lead.deadline, today) if show_due else None,
                lead.lead_type.label,
            ]
            out.line(*values)
            ws.cell(row=out.row - 1, column=4).alignment = LEFT_TOP
            row = out.row - 1
            for col in (2, 3):
                ws.cell(row=row, column=col).alignment = LEFT_TOP_WRAP
            link = ws.cell(row=row, column=1)
            link.hyperlink = strip_tracking(lead.best_url)
            link.font = LINK_FONT
            if show_pay and not lead.pay_stated:
                ws.cell(row=row, column=3).font = MUTED_FONT
            if show_due:
                due = ws.cell(row=row, column=4)
                if _due_soon(lead, today):
                    due.fill = DUE_SOON_FILL
                    due.font = DUE_SOON_FONT
        more = len(leads) - len(top)
        note = f"{more} more on 'All leads'. " if more > 0 else ""
        out.line(note + SORT_NOTE, muted=True)
        ws.cell(row=out.row - 1, column=1).alignment = TOP  # spills across, like row 2
        out.line(MODEL_NOTE, muted=True)
        ws.cell(row=out.row - 1, column=1).alignment = TOP

    config, summary = info.config, info.summary
    if config is not None:
        c = config.criteria
        out.section("Criteria")
        rate = f"${c.min_hourly_rate:,.0f}/hr" if c.min_hourly_rate is not None else "any"
        out.line("Minimum pay", rate)
        out.line("Leads with no stated pay", "kept" if c.include_unknown_pay else "dropped")
        out.line("Remote only", "yes" if c.remote_only else "no")
        all_types = set(c.lead_types) == set(LeadType) or not c.lead_types
        out.line("Lead types", "any" if all_types else ", ".join(t.label for t in c.lead_types))
        out.line("Looked back", f"{c.lookback_days} days")
        out.line("Minimum confidence", f"{c.min_confidence:.0%}")
        if c.include_keywords:
            out.line("Must mention one of", ", ".join(c.include_keywords))
        if c.exclude_keywords:
            out.line("Skip if it mentions", ", ".join(c.exclude_keywords))
        out.line("Model", info.model_label or config.llm.label)

    if summary is not None:
        out.section("Funnel", "Count", "Change")
        steps = [
            ("Collected from sources", summary.raw_leads),
            ("After keyword, date and duplicate filter", summary.after_prefilter),
            ("Not seen in an earlier run", summary.after_seen_filter),
            *(
                [("Sent to the model (llm.max_items_per_run)", summary.sent_to_model)]
                if summary.sent_to_model and summary.sent_to_model != summary.after_seen_filter
                else []
            ),
            ("Opportunities the model found", summary.extracted),
            ("Meet your criteria", summary.after_criteria),
            ("After de-duplication", summary.after_dedupe),
            (_link_label(summary), summary.after_validation),
        ]
        first_count = out.row
        previous: int | None = None
        for label, count in steps:
            # The model can find several leads in one roundup post, so the count can rise.
            change = None if previous is None or count == previous else count - previous
            out.line(label, count, change)
            ws.cell(row=out.row - 1, column=3).number_format = SIGNED
            previous = count
        # Excel draws the funnel as bars inside the Count cells.
        ws.conditional_formatting.add(
            f"B{first_count}:B{out.row - 1}",
            DataBarRule(start_type="num", start_value=0, end_type="max", color="9DB9DA"),
        )
        if summary.closed_before_model or summary.reposts_collapsed:
            out.line(
                "Dropped before the model",
                f"{summary.closed_before_model} closed per source; "
                f"{summary.reposts_collapsed} re-posts folded",
                muted=True,
            )
            ws.cell(row=out.row - 1, column=2).alignment = TOP  # one line, spills right
        if summary.llm_input_tokens:
            out.line(
                "LLM tokens",
                f"{summary.llm_input_tokens:,} in / {summary.llm_output_tokens:,} out",
                muted=True,
            )

        if leads:
            out.section("Colour key", "Meaning")
            for status, meaning in LINK_LEGEND.items() if summary.links_checked else ():
                out.line(status.label, meaning)
                ws.cell(row=out.row - 1, column=2).alignment = TOP  # one line, spills right
                fill, color = STATUS_STYLE[status]
                label = ws.cell(row=out.row - 1, column=1)
                label.font = Font(color=color, bold=status is not LinkStatus.OK)
                if fill:
                    label.fill = PatternFill(start_color=fill, end_color=fill, fill_type="solid")
            out.line("Due soon", f"Due in {DUE_SOON_DAYS} days or less.")
            ws.cell(row=out.row - 1, column=2).alignment = TOP
            ws.cell(row=out.row - 1, column=1).fill = DUE_SOON_FILL
            ws.cell(row=out.row - 1, column=1).font = DUE_SOON_FONT

        if summary.source_stats:
            out.section("Sources", "Items", "Older than lookback", "Status")
            for name, stats in summary.source_stats.items():
                status = stats.error or ("OK" if stats.leads else "OK, nothing new")
                if stats.over_limit and not stats.error:
                    status += f"; {stats.over_limit} more over the source's limit"
                if stats.undated and not stats.error:
                    status += f"; {stats.undated} with no date (lookback can't screen them)"
                if stats.off_keywords and not stats.error:
                    status += f"; {stats.off_keywords} more didn't match its keywords"
                out.line(name, stats.leads, stats.too_old or "", status)

    if leads:
        out.section("Leads by type", "Leads")
        for name, count in Counter(lead.lead_type.label for lead in leads).most_common():
            out.line(name, count)
        out.section("Leads by source", "Leads")
        for name, count in Counter(lead.source for lead in leads).most_common():
            out.line(name, count)

    if summary is not None and summary.errors:
        out.section("Problems")
        for error in summary.errors:
            out.line(error)


TOP_LEADS = 5
MODEL_NOTE = (
    "Columns marked (model) were written by the language model from the notice. "
    "Due dates come from the source's own field where it has one."
)


def due_label(deadline: date | None, today: date) -> str:
    """'Dec 15, 7 days' / 'Dec 8, today' / 'Jan 7, 2027, 30 days'."""
    if deadline is None:
        return ""
    left = days_left(deadline, today) or 0
    day = f"{deadline:%b} {deadline.day}"
    if deadline.year != today.year:
        day += f", {deadline.year}"
    when = "today" if left == 0 else "1 day" if left == 1 else f"{left} days"
    return f"{day}, {when}"


LINK_LEGEND = {
    LinkStatus.OK: "The posting page loaded.",
    LinkStatus.UNVERIFIED: "The site blocked the check or timed out. Open it yourself; "
    "it is usually fine.",
    LinkStatus.ROBOTS: "The site's robots.txt asks tools not to fetch that page, so it "
    "wasn't checked.",
}


def _pay_summary(lead: Lead) -> str:
    low, high = _hourly(lead.pay_hourly_min), _hourly(lead.pay_hourly_max)
    if high is not None and low is not None:
        tilde = "~" if lead.pay_estimated else ""
        span = f"${low:,.0f}" if low == high else f"${low:,.0f}-{high:,.0f}"
        return f"{tilde}{span}/hr"
    return lead.pay_text or "Not stated"


def _link_label(summary: RunSummary) -> str:
    if not summary.links_checked:
        return "Kept (links not checked)"
    if not summary.after_validation:
        return "After link check (kept)"
    return f"After link check ({summary.link_ok} OK, {summary.link_flagged} flagged)"


# --- filtered out ----------------------------------------------------------------

STAGE_ORDER = ["closed", "repost", "keywords", "duplicate", "model", "criteria", "link check"]
# A light tint per stage so rows group at a glance; text stays at 4.5:1 or better.
STAGE_STYLE = {
    "closed": ("F8D7DA", "7A1E26"),
    "repost": ("EDEDED", "404040"),
    "keywords": ("EDEDED", "404040"),
    "duplicate": ("EDEDED", "404040"),
    "model": ("DCE6F1", "1F3A5F"),
    "criteria": ("FFF2CC", "6B4E00"),
    "link check": ("F8D7DA", "7A1E26"),
}


PRE_MODEL_STAGES = ("closed", "repost", "keywords", "duplicate")


def _write_rejected(ws: Worksheet, rejected: list[Rejection]) -> None:
    columns = [
        ("Stage", 12),
        ("Reason", 56),
        ("Title", 40),
        ("Organization", 22),
        ("Source", 24),
        ("Link", 8),
    ]
    _header(ws, columns)
    ws.freeze_panes = "A2"
    ws.auto_filter.ref = f"A1:F{max(len(rejected) + 1, 2)}"
    if not rejected:
        ws.cell(row=2, column=1, value="Nothing was filtered out.").font = MUTED_FONT
        return

    def order(r: Rejection) -> tuple[int, str]:
        stage = STAGE_ORDER.index(r.stage) if r.stage in STAGE_ORDER else len(STAGE_ORDER)
        return (stage, r.title.lower())

    widths = [width for _, width in columns]
    for row, item in enumerate(sorted(rejected, key=order), 2):
        # Posts dropped before the model read them have no organization yet.
        organization = item.organization or (
            "(not read)" if item.stage in PRE_MODEL_STAGES else "(none named)"
        )
        values = [
            item.stage.capitalize(),
            scrub_contacts(item.reason),
            scrub_contacts(item.title),
            organization,
            item.source,
        ]
        for col, value in enumerate(values, 1):
            cell = ws.cell(row=row, column=col, value=value)
            cell.alignment = TOP_WRAP
            cell.border = RULE
            if row % 2 == 1:
                cell.fill = BAND_FILL
        if not item.organization:
            ws.cell(row=row, column=4).font = MUTED_FONT
        stage_fill, stage_color = STAGE_STYLE.get(item.stage, (None, "404040"))
        stage = ws.cell(row=row, column=1)
        if stage_fill:
            stage.fill = PatternFill(
                start_color=stage_fill, end_color=stage_fill, fill_type="solid"
            )
        stage.font = Font(color=stage_color)
        ws.row_dimensions[row].height = _fit_height(
            [(str(v or ""), w) for v, w in zip(values, widths, strict=False)]
        )
        link = ws.cell(row=row, column=6, value="Open" if item.url else "")
        link.alignment = TOP
        link.border = RULE
        if row % 2 == 1:
            link.fill = BAND_FILL
        if item.url:
            link.hyperlink = strip_tracking(item.url)
            link.font = LINK_FONT
