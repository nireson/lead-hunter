"""Render an .xlsx sheet (and terminal output) to HTML for README screenshots.

This is a docs helper, not part of the tool. It approximates how Excel draws
the sheet: column widths, fills, fonts, wrapping, number formats and the
sheet tabs, so a headless browser can screenshot it without Excel installed.

    uv run python scripts/render_workbook.py sheet output/demo-leads.xlsx "All leads" out.html \
        [--cols N] [--rows N] [--caption TEXT]
    uv run python scripts/render_workbook.py terminal demo-output.txt "command" out.html
    uv run python scripts/render_workbook.py yaml config.yaml out.html [--caption TEXT]

--hide leaves out columns by header and --plain drops the row numbers and
column letters. --cols and --rows limit the render to the first N visible columns, and to the
first N rows or a range of rows (--rows 22-34), so a
screenshot can be small enough to read in a README. Hidden columns are skipped,
as in Excel. --caption adds a strip above the page, used for the GIF's steps.
Each page records its rendered height and table width in <body data-h data-w>,
which make_demo.sh reads (via Chrome's --dump-dom) to size the screenshot.
"""

from __future__ import annotations

import argparse
import html
import re
from datetime import date, datetime
from pathlib import Path

from openpyxl import load_workbook
from openpyxl.cell.cell import Cell
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.worksheet import Worksheet

# Records the page height so make_demo.sh can size each screenshot to its content.
MEASURE = (
    "<script>var t = document.querySelector('table');"
    "document.body.setAttribute('data-h', Math.ceil(document.body.getBoundingClientRect().height));"
    "document.body.setAttribute('data-w', t ? Math.ceil(t.getBoundingClientRect().width) : 0);"
    "</script>"
)
FONT = "Calibri, 'Segoe UI', 'Helvetica Neue', Arial, sans-serif"
PX_PER_CHAR = 7.0
ROW_PX = 20


CAPTION_CSS = (
    f".cap {{ background:#0f2540; color:#fff; padding:12px 18px; font:600 17px {FONT}; }}"
    ".cap span { color:#9db9da; font-weight:700; margin-right:10px; }"
)


def _caption(text: str | None) -> str:
    if not text:
        return ""
    step, _, rest = text.partition(" ")
    if re.fullmatch(r"\d+/\d+", step):
        return f'<div class="cap"><span>{html.escape(step)}</span>{html.escape(rest)}</div>'
    return f'<div class="cap">{html.escape(text)}</div>'


def _databars(ws: Worksheet) -> dict[str, tuple[float, str]]:
    """Cell -> (fraction, color) for Excel data bars, so the screenshot shows them too."""
    bars: dict[str, tuple[float, str]] = {}
    for rng in ws.conditional_formatting:
        for rule in rng.rules:
            if rule.type != "dataBar" or rule.dataBar is None:
                continue
            color = _color(rule.dataBar.color) or "#9db9da"
            coords = [c for r in ws[str(rng.sqref)] for c in (r if isinstance(r, tuple) else (r,))]
            values = [c.value for c in coords if isinstance(c.value, int | float)]
            top = max(values, default=0) or 1
            for c in coords:
                if isinstance(c.value, int | float):
                    bars[c.coordinate] = (max(c.value, 0) / top, color)
    return bars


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
        if fmt.startswith("mmm"):  # the Due column: "Dec 15, 2026"
            return f"{value:%b} {value.day}, {value.year}"
        return value.strftime("%Y-%m-%d")
    if isinstance(value, int | float) and not isinstance(value, bool):
        if '" days"' in fmt:  # the Days left column
            return "today" if value == 0 else "1 day" if value == 1 else f"{value:,.0f} days"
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


def _cell_style(
    cell: Cell, width_px: int, overflow: bool = False, bar: tuple[float, str] | None = None
) -> str:
    parts = [f"width:{width_px}px", f"max-width:{width_px}px"]
    if bar is not None:
        pct = round(bar[0] * 100)
        parts.append(
            f"background:linear-gradient(90deg,{bar[1]} 0,{bar[1]} {pct}%,transparent {pct}%)"
        )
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
    path: Path,
    sheet_name: str,
    rows: tuple[int, int] = (1, 60),
    max_cols: int | None = None,
    caption: str | None = None,
    hide: tuple[str, ...] = (),
    plain: bool = False,
) -> str:
    wb = load_workbook(path)
    ws: Worksheet = wb[sheet_name]
    bars = _databars(ws)
    gridlines = ws.sheet_view.showGridLines is not False
    columns = []  # (column number, width in px) for visible columns
    for col in range(1, ws.max_column + 1):
        dim = ws.column_dimensions.get(get_column_letter(col))
        if dim is not None and dim.hidden:
            continue
        if ws.cell(row=1, column=col).value in hide:
            continue
        chars = dim.width if dim is not None and dim.width else 8.43
        columns.append((col, round(chars * PX_PER_CHAR + 5)))
    hidden_right = 0
    if max_cols and len(columns) > max_cols:
        last_used = max(
            (c for c in range(1, ws.max_column + 1) if ws.cell(row=1, column=c).value), default=0
        )
        hidden_right = sum(1 for c, _ in columns[max_cols:] if c <= last_used)
        columns = columns[:max_cols]
    widths = [w for _, w in columns]
    more_px = 150 if hidden_right else 0

    rows_html = []
    header = "".join(
        f'<th class="colhead" style="width:{w}px">{get_column_letter(c)}</th>' for c, w in columns
    )
    if hidden_right:
        # The sheet goes on: say so, rather than letting the image end mid-sheet.
        header += f'<th class="colhead more" style="width:{more_px}px"></th>'
    if not plain:
        rows_html.append(f'<tr><th class="corner" style="width:34px"></th>{header}</tr>')
    first, last = rows
    for r in range(first, min(ws.max_row, last) + 1):
        height = ws.row_dimensions[r].height
        rowstyle = f' style="height:{height * 1.33:.0f}px"' if height else ""
        cells = []
        for i, (c, width) in enumerate(columns):
            cell = ws.cell(row=r, column=c)
            text = html.escape(_display(cell)).replace("\n", "<br>")
            right = ws.cell(row=r, column=columns[i + 1][0]).value if i + 1 < len(columns) else None
            spill = isinstance(cell.value, str) and right is None
            style = _cell_style(cell, width - 9, overflow=spill, bar=bars.get(cell.coordinate))
            cells.append(f'<td style="{style}">{text}</td>')
        if hidden_right:
            label = f"+{hidden_right} more columns &rarr;" if r == first else ""
            cells.append(f'<td class="more">{label}</td>')
        gutter = "" if plain else f'<th class="rowhead">{r}</th>'
        rows_html.append(f"<tr{rowstyle}>{gutter}{''.join(cells)}</tr>")

    def tab(name: str) -> str:
        color = _color(wb[name].sheet_properties.tabColor) or "#217346"
        active = name == sheet_name
        style = f"border-bottom:3px solid {color}" + (";background:#fff" if active else "")
        cls = "tab active" if active else "tab"
        return f'<span class="{cls}" style="{style}">{html.escape(name)}</span>'

    tabs = "".join(tab(name) for name in wb.sheetnames)
    table_px = sum(widths) + (0 if plain else 36) + more_px
    grid = "#e3e3e3" if gridlines else "transparent"
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
body {{ margin:0; background:#f3f3f3; font-family:{FONT}; font-size:14.5px; color:#1b1b1b; }}
td.more {{ border:none; background:linear-gradient(90deg,#ffffff00,#f3f3f3 60%); color:#555;
      font-size:13px; text-align:right; white-space:nowrap; vertical-align:top;
      padding-right:10px; }}
.bar {{ background:#217346; color:#fff; padding:9px 16px; font:600 14px {FONT}; }}
.bar span {{ opacity:.8; font-weight:400; margin-left:10px; }}
.wrap {{ overflow:hidden; background:#fff; padding-bottom:12px; }}
table {{ border-collapse:collapse; table-layout:fixed; }}
td {{ border:1px solid {grid}; padding:3px 4px; overflow:hidden; text-overflow:clip;
      line-height:1.3; min-height:{ROW_PX}px; }}
th.colhead, th.corner {{ background:#f3f3f3; color:#555; font-weight:400; font-size:12px;
      border:1px solid #d4d4d4; height:20px; }}
th.rowhead {{ background:#f3f3f3; color:#555; font-weight:400; font-size:12px; width:34px;
      min-width:34px; border:1px solid #d4d4d4; vertical-align:top; padding-top:4px; }}
.tabs {{ background:#f3f3f3; padding-top:0; margin-top:0; border-bottom:1px solid #d4d4d4;
      border-top:1px solid #d4d4d4; padding:0 0 0 44px; height:30px; white-space:nowrap; }}
.tab {{ display:inline-block; padding:6px 16px 3px; font-size:13px; color:#444;
      margin-right:2px; }}
.tab.active {{ color:#1b1b1b; font-weight:700; }}
{CAPTION_CSS}
</style></head><body>
{_caption(caption)}
<div class="bar">{html.escape(path.name)}<span>{html.escape(sheet_name)}</span></div>
<div class="wrap"><table style="width:{table_px}px">{"".join(rows_html)}</table></div>
<div class="tabs">{tabs}</div>
{MEASURE}
</body></html>"""


def render_terminal(text: str, command: str, caption: str | None = None) -> str:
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
pre {{ margin:0; padding:18px 22px; color:#d7dae0; white-space:pre-wrap;
      font:15px/1.45 Menlo, 'SF Mono', Consolas, monospace; }}
.p {{ color:#98c379; }} b {{ color:#ffffff; }} .ok {{ color:#98c379; }}
.h {{ color:#61afef; font-weight:700; }} .dim {{ color:#7f848e; }}
{CAPTION_CSS}
</style></head><body>{_caption(caption)}<div class="win">
<div class="title"><span class="dot" style="background:#e06c75"></span><span class="dot"
style="background:#e5c07b"></span><span class="dot" style="background:#98c379"></span></div>
<pre><span class="p">$</span> {html.escape(command)}
{body}</pre></div>{MEASURE}</body></html>"""


_YAML_KEY = re.compile(r"^(\s*(?:- )?)([A-Za-z_][\w-]*)(:)(.*)$")


def render_yaml(text: str, filename: str, caption: str | None = None) -> str:
    """A config file as an editor would show it: comments dim, keys colored."""
    lines = []
    for raw in text.rstrip().splitlines():
        code, hash_, comment = (
            raw.partition(" #")
            if not raw.lstrip().startswith("#")
            else (
                "",
                "",
                raw,
            )
        )
        out = html.escape(code)
        match = _YAML_KEY.match(code)
        if match:
            lead, key, colon, rest = match.groups()
            out = (
                f"{html.escape(lead)}<span class='k'>{html.escape(key)}</span>{colon}"
                f"<span class='v'>{html.escape(rest)}</span>"
            )
        if comment:
            out += f"<span class='c'>{html.escape((' #' if hash_ else '') + comment)}</span>"
        lines.append(out)
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><style>
body {{ margin:0; background:#1e2127; }}
.title {{ background:#2c313a; padding:9px 16px; color:#abb2bf;
      font:13px Menlo, 'SF Mono', Consolas, monospace; }}
pre {{ margin:0; padding:14px 22px; color:#d7dae0;
      font:14px/1.45 Menlo, 'SF Mono', Consolas, monospace; }}
.k {{ color:#e5c07b; }} .v {{ color:#98c379; }} .c {{ color:#7f848e; font-style:italic; }}
{CAPTION_CSS}
</style></head><body>{_caption(caption)}<div class="title">{html.escape(filename)}</div>
<pre>{chr(10).join(lines)}</pre>{MEASURE}</body></html>"""


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    sub = parser.add_subparsers(dest="mode", required=True)
    sheet = sub.add_parser("sheet")
    sheet.add_argument("xlsx", type=Path)
    sheet.add_argument("sheet")
    sheet.add_argument("out", type=Path)
    sheet.add_argument("--cols", type=int)
    sheet.add_argument("--hide", default="", help="Comma-separated column headers to leave out.")
    sheet.add_argument(
        "--plain", action="store_true", help="No row numbers or column letters (GIF frames)."
    )
    sheet.add_argument(
        "--rows", default="60", help="Last row (e.g. 30) or a range of rows (e.g. 22-34)."
    )
    term = sub.add_parser("terminal")
    term.add_argument("text", type=Path)
    term.add_argument("command")
    term.add_argument("out", type=Path)
    yml = sub.add_parser("yaml")
    yml.add_argument("config", type=Path)
    yml.add_argument("out", type=Path)
    yml.add_argument("--name", default=None, help="File name shown in the title bar.")
    for p in (sheet, term, yml):
        p.add_argument("--caption")
    args = parser.parse_args(argv)
    if args.mode == "terminal":
        page = render_terminal(args.text.read_text(), args.command, args.caption)
    elif args.mode == "yaml":
        page = render_yaml(args.config.read_text(), args.name or args.config.name, args.caption)
    else:
        first, _, last = args.rows.rpartition("-")
        rows = (int(first) if first else 1, int(last))
        hide = tuple(h.strip() for h in args.hide.split(",") if h.strip())
        page = render_sheet(
            args.xlsx, args.sheet, rows, args.cols, args.caption, hide=hide, plain=args.plain
        )
    args.out.write_text(page)


if __name__ == "__main__":
    main()
