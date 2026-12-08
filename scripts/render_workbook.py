"""Render an .xlsx sheet (and terminal output) to HTML for README screenshots.

This is a docs helper, not part of the tool. It approximates how Excel draws
the sheet: column widths, fills, fonts, wrapping, number formats and the
sheet tabs, so a headless browser can screenshot it without Excel installed.

    uv run python scripts/render_workbook.py output/demo-leads.xlsx "All leads" out.html [COLS]
    uv run python scripts/render_workbook.py --terminal demo-output.txt "command" out.html

COLS limits the render to the first COLS visible columns, so a screenshot can be
narrow enough to read in a README. Hidden columns are skipped, as in Excel.
Each page records its rendered height in <body data-h>, which make_demo.sh reads
(via Chrome's --dump-dom) to size the screenshot to the content.
"""

from __future__ import annotations

import html
import re
import sys
from datetime import date, datetime
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.cell.cell import Cell
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

# Records the page height so make_demo.sh can size each screenshot to its content.
MEASURE = (
    "<script>document.body.setAttribute('data-h', "
    "Math.ceil(document.body.getBoundingClientRect().height))</script>"
)
FONT = "Calibri, 'Segoe UI', 'Helvetica Neue', Arial, sans-serif"
PX_PER_CHAR = 7.0
ROW_PX = 20


def _color(value: object) -> str | None:
    rgb = getattr(value, "rgb", None)
    if isinstance(rgb, str) and len(rgb) == 8 and rgb != "00000000":
        return f"#{rgb[2:]}"
    return None


def _display(cell: Cell) -> str:
    value = cell.value
    if value is None:
        return ""
    fmt = cell.number_format or "General"
    if isinstance(value, datetime | date):
        return value.strftime("%Y-%m-%d")
    if isinstance(value, int | float) and not isinstance(value, bool):
        if fmt.startswith("+"):
            return f"{value:+,.0f}"
        if "%" in fmt:
            return f"{value:.0%}"
        if '"~$"' in fmt:
            return f"~${value:,.0f}"
        if '"$"' in fmt:
            return f"${value:,.0f}"
        return f"{value:g}"
    return str(value)


def _cell_style(cell: Cell, width_px: int, overflow: bool = False) -> str:
    parts = [f"width:{width_px}px", f"max-width:{width_px}px"]
    if overflow:  # Excel lets unwrapped text spill into empty cells to the right
        parts.append("overflow:visible")
    fill = cell.fill
    if fill is not None and fill.fill_type == "solid":
        color = _color(fill.fgColor)
        if color:
            parts.append(f"background:{color}")
    font = cell.font
    if font is not None:
        if font.b:
            parts.append("font-weight:700")
        if font.i:
            parts.append("font-style:italic")
        if font.u:
            parts.append("text-decoration:underline")
        color = _color(font.color)
        if color:
            parts.append(f"color:{color}")
        if font.sz and float(font.sz) != 11:
            parts.append(f"font-size:{float(font.sz) * 1.33:.0f}px")
    align = cell.alignment
    wrap = bool(align is not None and align.wrap_text)
    parts.append("white-space:normal" if wrap else "white-space:nowrap")
    vertical = (align.vertical if align is not None else None) or "bottom"
    parts.append(f"vertical-align:{'middle' if vertical == 'center' else vertical}")
    horizontal = align.horizontal if align is not None else None
    if horizontal in ("right", "center", "left"):
        parts.append(f"text-align:{horizontal}")
    elif isinstance(cell.value, int | float) and not isinstance(cell.value, bool):
        parts.append("text-align:right")
    border = cell.border
    if border is not None and border.bottom is not None and border.bottom.style:
        parts.append(f"border-bottom:1px solid {_color(border.bottom.color) or '#999'}")
    return ";".join(parts)


def render_sheet(
    path: Path, sheet_name: str, max_rows: int = 60, max_cols: int | None = None
) -> str:
    wb = load_workbook(path)
    ws: Worksheet = wb[sheet_name]
    gridlines = ws.sheet_view.showGridLines is not False
    columns = []  # (column number, width in px) for visible columns
    for col in range(1, ws.max_column + 1):
        dim = ws.column_dimensions.get(get_column_letter(col))
        if dim is not None and dim.hidden:
            continue
        chars = dim.width if dim is not None and dim.width else 8.43
        columns.append((col, round(chars * PX_PER_CHAR + 5)))
    if max_cols:
        columns = columns[:max_cols]
    widths = [w for _, w in columns]

    rows_html = []
    header = "".join(
        f'<th class="colhead" style="width:{w}px">{get_column_letter(c)}</th>' for c, w in columns
    )
    rows_html.append(f'<tr><th class="corner" style="width:34px"></th>{header}</tr>')
    for r in range(1, min(ws.max_row, max_rows) + 1):
        height = ws.row_dimensions[r].height
        rowstyle = f' style="height:{height * 1.33:.0f}px"' if height else ""
        cells = []
        for i, (c, width) in enumerate(columns):
            cell = ws.cell(row=r, column=c)
            text = html.escape(_display(cell)).replace("\n", "<br>")
            right = ws.cell(row=r, column=columns[i + 1][0]).value if i + 1 < len(columns) else None
            spill = isinstance(cell.value, str) and right is None
            style = _cell_style(cell, width - 9, overflow=spill)
            cells.append(f'<td style="{style}">{text}</td>')
        rows_html.append(f'<tr{rowstyle}><th class="rowhead">{r}</th>{"".join(cells)}</tr>')

    tabs = "".join(
        f'<span class="tab{" active" if name == sheet_name else ""}">{html.escape(name)}</span>'
        for name in wb.sheetnames
    )
    grid = "#e3e3e3" if gridlines else "transparent"
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
body {{ margin:0; background:#fff; font-family:{FONT}; font-size:14.5px; color:#1b1b1b; }}
.bar {{ background:#217346; color:#fff; padding:9px 16px; font:600 14px {FONT}; }}
.bar span {{ opacity:.8; font-weight:400; margin-left:10px; }}
.wrap {{ overflow:hidden; }}
table {{ border-collapse:collapse; table-layout:fixed; }}
td {{ border:1px solid {grid}; padding:3px 4px; overflow:hidden; text-overflow:clip;
      line-height:1.3; min-height:{ROW_PX}px; }}
th.colhead, th.corner {{ background:#f3f3f3; color:#555; font-weight:400; font-size:12px;
      border:1px solid #d4d4d4; height:20px; }}
th.rowhead {{ background:#f3f3f3; color:#555; font-weight:400; font-size:12px; width:34px;
      min-width:34px; border:1px solid #d4d4d4; vertical-align:top; padding-top:4px; }}
.tabs {{ background:#f3f3f3; margin-top:14px;
      border-top:1px solid #d4d4d4; padding:0 0 0 44px; height:30px; white-space:nowrap; }}
.tab {{ display:inline-block; padding:6px 16px; font-size:13px; color:#444; }}
.tab.active {{ background:#fff; color:#217346; font-weight:700;
      border-bottom:3px solid #217346; padding-bottom:3px; }}
</style></head><body>
<div class="bar">{html.escape(path.name)}<span>{html.escape(sheet_name)}</span></div>
<div class="wrap"><table style="width:{sum(widths) + 36}px">{"".join(rows_html)}</table></div>
<div class="tabs">{tabs}</div>
{MEASURE}
</body></html>"""


def render_terminal(text: str, command: str) -> str:
    lines = []
    for raw in text.rstrip().splitlines():
        line = html.escape(raw)
        if " | " in raw and not raw.startswith(" "):
            line = f"<b>{line}</b>"
        elif raw in ("Sources", "Funnel"):  # cli.py prints these bold blue on a terminal
            line = f'<span class="h">{line}</span>'
        elif raw.startswith("Wrote "):
            line = f'<b class="ok">{line}</b>'
        else:
            line = re.sub(
                r"(\((?:[+-]\d+|\d+ older than lookback)\))", r'<span class="dim">\1</span>', line
            )
            if raw.strip().startswith("links:") or raw.startswith("LLM tokens"):
                line = f'<span class="dim">{line}</span>'
        lines.append(line)
    body = "\n".join(lines)
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
body {{ margin:0; background:#1e2127; }}
.win {{ margin:0; padding:0; }}
.title {{ background:#2c313a; padding:10px 14px; }}
.dot {{ display:inline-block; width:12px; height:12px; border-radius:50%; margin-right:6px; }}
pre {{ margin:0; padding:18px 22px; color:#d7dae0;
      font:15px/1.45 Menlo, 'SF Mono', Consolas, monospace; }}
.p {{ color:#98c379; }} b {{ color:#ffffff; }} .ok {{ color:#98c379; }}
.h {{ color:#61afef; font-weight:700; }} .dim {{ color:#7f848e; }}
</style></head><body><div class="win">
<div class="title"><span class="dot" style="background:#e06c75"></span><span class="dot"
style="background:#e5c07b"></span><span class="dot" style="background:#98c379"></span></div>
<pre><span class="p">$</span> {html.escape(command)}
{body}</pre></div>{MEASURE}</body></html>"""


def main(argv: list[str]) -> None:
    if argv[:1] == ["--terminal"]:
        _, text_path, command, out = argv
        Path(out).write_text(render_terminal(Path(text_path).read_text(), command))
        return
    xlsx, sheet, out, *rest = argv
    max_cols = int(rest[0]) if rest else None
    Path(out).write_text(render_sheet(Path(xlsx), sheet, max_cols=max_cols))


if __name__ == "__main__":
    main(sys.argv[1:])
