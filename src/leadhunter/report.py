"""A single-file HTML lead board: the run's leads, why each one fits, and what was dropped.

Static output: inline CSS and a little inline JS (sort, filter), no network, no CDN.
Every value from a feed or the model is escaped, and only http(s) links are made clickable.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import UTC, date, datetime
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

from leadhunter.duedates import days_left
from leadhunter.export import STAGE_ORDER, due_label
from leadhunter.filters import strip_tracking
from leadhunter.models import Lead, Rejection, RunSummary
from leadhunter.scrub import scrub_contacts

_SLOT = re.compile(r"\{\{(\w+)\}\}")

STAGE_TEXT = {
    "closed": ("Closed", "past the due date the source itself gives, so the model never saw it"),
    "repost": ("Older copies", "amended or re-posted notices; only the newest is kept"),
    "keywords": (
        "Off topic",
        "dropped at collection, before the notices are counted above: none of the source's keywords appear",
    ),
    "duplicate": ("Duplicates", "the same opportunity seen twice"),
    "model": ("Judged not a fit", "the model read the notice and said no, with its reason"),
    "criteria": ("Missed your criteria", "failed a rule in the config, such as minimum pay"),
    "link check": ("Dead link", "the posting page could not be found"),
}


def _e(value: object) -> str:
    return escape(scrub_contacts(str(value)), quote=True)


def _safe_url(url: str | None) -> str | None:
    if not url:
        return None
    clean = strip_tracking(url)
    return clean if urlsplit(clean).scheme in ("http", "https") else None


def _fit(confidence: float) -> tuple[str, str]:
    if confidence >= 0.8:
        return "Strong", "strong"
    if confidence >= 0.6:
        return "Likely", "likely"
    return "Possible", "possible"


def reasons(lead: Lead, today: date) -> list[str]:
    """Plain-language reasons the lead is on the board, in the order a reader wants them."""
    out: list[str] = []
    if lead.match_reason:
        out.append(lead.match_reason.strip())
    label, _ = _fit(lead.confidence)
    out.append(
        f"The model rated its own confidence in this match at {lead.confidence:.0%} ({label.lower()})."
    )
    if lead.deadline:
        where = (
            "taken from the source's own due-date field"
            if lead.deadline_from_source
            else "read from the posting page"
            if lead.deadline_from_page
            else "read from the notice text by the model; check it"
        )
        out.append(f"Still open: due {due_label(lead.deadline, today)}, {where}.")
    else:
        out.append("No due date was found, so it is listed last. Check the posting.")
    if lead.lead_type.value != "other":
        out.append(f"Kind of opportunity: {lead.lead_type.label}.")
    if lead.location:
        out.append(f"Place: {lead.location}.")
    if lead.pay_text:
        out.append(f"Money mentioned: {lead.pay_text}.")
    if lead.tags:
        out.append("Tagged by the model: " + ", ".join(lead.tags) + ".")
    return out


def _lead_row(lead: Lead, today: date) -> str:
    fit_label, fit_class = _fit(lead.confidence)
    left = days_left(lead.deadline, today) if lead.deadline else None
    due_sort = lead.deadline.isoformat() if lead.deadline else "9999-12-31"
    due_text = due_label(lead.deadline, today) if lead.deadline else "No date found"
    urgent = " urgent" if left is not None and left <= 3 else ""
    url = _safe_url(lead.best_url)
    title = _e(lead.title)
    title_html = (
        f'<a href="{escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">{title}</a>'
        if url
        else title
    )
    all_reasons = reasons(lead, today)
    why = f'<p class="why">{_e(all_reasons[0])}</p>' if lead.match_reason else ""
    items = "".join(f"<li>{_e(r)}</li>" for r in all_reasons[1 if lead.match_reason else 0 :])
    listing = (
        f'<a class="listing" href="{escape(url, quote=True)}" target="_blank" '
        f'rel="noopener noreferrer">Open the public listing</a>'
        if url
        else ""
    )
    search = " ".join(
        [lead.title, lead.organization, lead.source, lead.lead_type.label, *lead.tags]
    ).lower()
    return (
        f'<tr data-search="{_e(search)}" data-source="{_e(lead.source)}" '
        f'data-type="{_e(lead.lead_type.label)}">'
        f'<td data-label="Fit" data-sort="{lead.confidence:.3f}"><span class="fit {fit_class}">'
        f"<b>{lead.confidence:.0%}</b> {fit_label}</span></td>"
        f'<td data-label="Lead" data-sort="{_e(lead.title.lower())}"><div class="title">{title_html}</div>'
        f'<div class="org">{_e(lead.organization)}</div>{why}'
        f"<details><summary>The rest of the score</summary><ul>{items}</ul>{listing}</details></td>"
        f'<td data-label="Due" data-sort="{due_sort}" class="due{urgent}">{_e(due_text)}</td>'
        f'<td data-label="Agency" class="agency" data-sort="{_e(lead.organization.lower())}">{_e(lead.organization)}</td>'
        f'<td data-label="Source" data-sort="{_e(lead.source.lower())}">{_e(lead.source)}</td>'
        "</tr>"
    )


def _summary_block(leads: list[Lead], rejected: list[Rejection], summary: RunSummary | None) -> str:
    kept_by_source = Counter(lead.source for lead in leads)
    collected: dict[str, int] = {}
    if summary is not None:
        collected = {name: s.leads for name, s in summary.source_stats.items()}
    names = list(dict.fromkeys([*collected, *kept_by_source]))
    biggest = max([collected.get(n, 0) for n in names] + list(kept_by_source.values()) + [1])
    rows = []
    for name in names:
        got, kept = collected.get(name, kept_by_source.get(name, 0)), kept_by_source.get(name, 0)
        rows.append(
            f'<li><span class="sname">{_e(name)}</span>'
            f'<span class="bar" style="--w:{got / biggest * 100:.0f}%;--k:{kept / biggest * 100:.0f}%">'
            f"<i></i></span><span class='n'>{kept} kept of {got}</span></li>"
        )
    stages = Counter(r.stage for r in rejected)
    order = [s for s in STAGE_ORDER if s in stages] + [s for s in stages if s not in STAGE_ORDER]
    drops = "".join(
        f"<li><b>{stages[s]}</b> {_e(STAGE_TEXT.get(s, (s.capitalize(), ''))[0].lower())}"
        f"<span>{_e(STAGE_TEXT.get(s, ('', ''))[1])}</span></li>"
        for s in order
    )
    collected_total = summary.raw_leads if summary else len(leads) + len(rejected)
    off_topic = sum(s.off_keywords for s in summary.source_stats.values()) if summary else 0
    funnel = (
        f"; {off_topic + collected_total} seen, {off_topic} off topic dropped at collection"
        if off_topic
        else ""
    )
    return (
        '<section class="summary">'
        f'<div class="big"><b>{len(leads)}</b> open leads <small>kept from {collected_total} notices '
        f"collected{funnel}</small></div>"
        f'<div><h2>By source</h2><ul class="sources">{"".join(rows)}</ul></div>'
        f'<div><h2>Filtered out, and why ({len(rejected)} in all)</h2><ul class="drops">{drops or "<li>Nothing was dropped.</li>"}</ul></div>'
        "</section>"
    )


def _rejected_block(rejected: list[Rejection]) -> str:
    if not rejected:
        return ""

    def order(r: Rejection) -> tuple[int, str]:
        idx = STAGE_ORDER.index(r.stage) if r.stage in STAGE_ORDER else len(STAGE_ORDER)
        return (idx, r.title.lower())

    rows = []
    for r in sorted(rejected, key=order):
        url = _safe_url(r.url)
        title = _e(r.title)
        if url:
            title = f'<a href="{escape(url, quote=True)}" target="_blank" rel="noopener noreferrer">{title}</a>'
        stage = STAGE_TEXT.get(r.stage, (r.stage.capitalize(), ""))[0]
        rows.append(
            f'<tr><td data-label="Dropped as">{_e(stage)}</td><td data-label="Reason">{_e(r.reason)}</td>'
            f'<td data-label="Notice">{title}<div class="org">{_e(r.organization or r.source)}</div></td></tr>'
        )
    return (
        f'<details class="dropped"><summary>Show the {len(rejected)} filtered-out notices</summary>'
        '<table class="plain"><thead><tr><th>Dropped as</th><th>Reason</th><th>Notice</th></tr></thead>'
        f"<tbody>{''.join(rows)}</tbody></table></details>"
    )


def render_html(
    leads: list[Lead],
    rejected: list[Rejection],
    summary: RunSummary | None = None,
    *,
    title: str = "Leads",
    generated: date | datetime | None = None,
    model_label: str | None = None,
    dated_note: str | None = None,
) -> str:
    """The whole board as one HTML string."""
    if isinstance(generated, datetime):
        today = generated.astimezone(UTC).date()
    else:
        today = generated or datetime.now(UTC).date()
    ordered = sorted(leads, key=lambda lead: (lead.deadline or date.max, -lead.confidence))
    sources = sorted({lead.source for lead in leads})
    types = sorted({lead.lead_type.label for lead in leads})
    options_s = "".join(f'<option value="{_e(s)}">{_e(s)}</option>' for s in sources)
    options_t = "".join(f'<option value="{_e(t)}">{_e(t)}</option>' for t in types)
    rows = "".join(_lead_row(lead, today) for lead in ordered)
    meta = [f"Run of {today:%B} {today.day}, {today.year}"]
    if model_label:
        meta.append(f"model: {model_label}")
    if dated_note:
        meta.append(dated_note)
    empty = "" if rows else "<p class='empty'>No open leads matched this time.</p>"
    return _fill(
        PAGE,
        {
            "title": _e(title),
            "meta": _e(" | ".join(meta)),
            "summary": _summary_block(leads, rejected, summary),
            "sources": options_s,
            "types": options_t,
            "rows": rows,
            "empty": empty,
            "rejected": _rejected_block(rejected),
        },
    )


def _fill(template: str, parts: dict[str, str]) -> str:
    """Fill every {{slot}} in one pass, so inserted text is never re-scanned for slots.

    An unknown slot name raises KeyError rather than leaving a stray {{name}} in the page.
    """
    return _SLOT.sub(lambda m: parts[m.group(1)], template)


def write_html(path: Path, *args: object, **kwargs: object) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_html(*args, **kwargs), encoding="utf-8")  # type: ignore[arg-type]
    return path


PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{title}} - lead board</title>
<style>
:root{--ink:#1d2127;--mut:#5b6470;--rule:#d9d4c7;--bg:#faf8f3;--card:#fff;--acc:#1f4e79;
--strong:#1f6b43;--likely:#8a5a00;--possible:#5b6470}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 -apple-system,"Segoe UI",Helvetica,Arial,sans-serif}
main{max-width:1080px;margin:0 auto;padding:28px 20px 60px}
h1{font:600 clamp(1.6rem,4vw,2.3rem)/1.15 Georgia,"Times New Roman",serif;margin:0 0 6px}
.meta{color:var(--mut);font-size:.92rem;margin:0 0 22px}
h2{font:600 .78rem/1 -apple-system,Helvetica,Arial,sans-serif;text-transform:uppercase;letter-spacing:.08em;color:var(--mut);margin:0 0 10px}
a{color:var(--acc)}
.summary{display:grid;grid-template-columns:1fr 1.4fr 1.4fr;gap:28px;padding:18px 0 22px;border-top:2px solid var(--ink);border-bottom:1px solid var(--rule);margin-bottom:22px}
.big{font:400 1rem/1.3 Georgia,serif}.big b{display:block;font-size:3.2rem;line-height:1;font-weight:600}
.big small{display:block;margin-top:8px;font:.9rem/1.4 -apple-system,Helvetica,Arial,sans-serif;color:var(--mut)}
ul{margin:0;padding:0;list-style:none}
.sources li{display:grid;grid-template-columns:1fr;gap:3px;margin-bottom:10px;font-size:.9rem}
.bar{display:block;height:8px;background:#e9e4d6;border-radius:4px;width:var(--w);min-width:6px;position:relative;overflow:hidden}
.bar i{position:absolute;left:0;top:0;bottom:0;background:var(--acc);width:calc(var(--k) / var(--w) * 100%);max-width:100%}
.sources .n{color:var(--mut);font-size:.82rem}
.drops li{font-size:.9rem;margin-bottom:8px}.drops b{font-size:1.1rem;margin-right:4px}
.drops span{display:block;color:var(--mut);font-size:.82rem}
.tools{display:flex;flex-wrap:wrap;gap:10px;margin:0 0 14px}
.tools input,.tools select{font:inherit;padding:8px 10px;border:1px solid var(--rule);border-radius:6px;background:var(--card);color:var(--ink);min-width:0}
.tools input{flex:1 1 220px;min-width:0}
main{overflow-wrap:anywhere}
.count{color:var(--mut);align-self:center;font-size:.9rem}
table{border-collapse:collapse;width:100%;background:var(--card)}
th,td{text-align:left;vertical-align:top;padding:12px 12px;border-bottom:1px solid var(--rule)}
thead th{font:600 .78rem/1 Helvetica,Arial,sans-serif;text-transform:uppercase;letter-spacing:.06em;color:var(--mut);background:var(--bg);border-bottom:2px solid var(--ink);padding:10px 12px}
.board thead th{user-select:none}
.board thead th button{font:inherit;color:inherit;text-transform:inherit;letter-spacing:inherit;background:none;border:0;padding:0;cursor:pointer}
.board thead th button:focus-visible{outline:2px solid var(--acc);outline-offset:3px}
.board thead th[aria-sort=ascending]::after{content:" \\25B2"}
.board thead th[aria-sort=descending]::after{content:" \\25BC"}
.title{font-weight:600}.title a{text-decoration-thickness:1px}
.org{color:var(--mut);font-size:.88rem}.title+.org{display:none}
.why{margin:6px 0 0;font-size:.93rem}
.fit{display:inline-block;white-space:nowrap;font-size:.85rem}.fit b{font-size:1.25rem;font-family:Georgia,serif}
.fit.strong{color:var(--strong)}.fit.likely{color:var(--likely)}.fit.possible{color:var(--possible)}
.due{white-space:nowrap;font-variant-numeric:tabular-nums}.due.urgent{color:#a02c1d;font-weight:600}
details{margin-top:8px;font-size:.92rem}summary{cursor:pointer;color:var(--acc)}
details ul{margin:8px 0 6px;padding-left:18px;list-style:disc}details li{margin-bottom:4px}
.listing{font-weight:600}
.plain td,.plain th{font-size:.88rem}
.dropped{margin-top:34px}.dropped>summary{font-size:1rem}
.empty{padding:30px 0;color:var(--mut)}
footer{margin-top:34px;color:var(--mut);font-size:.84rem;border-top:1px solid var(--rule);padding-top:14px}
@media(max-width:760px){
.summary{grid-template-columns:1fr;gap:20px}
table,thead,tbody,tr,td{display:block}
thead{display:none}
.board tbody tr{display:flex;flex-wrap:wrap;align-items:baseline}
td[data-label=Fit],td.due{order:1;flex:0 0 auto}td.due{margin-left:auto}
td[data-label=Lead]{order:2;flex:0 0 100%}td[data-label=Source]{order:3;flex:0 0 100%}
tr{background:var(--card);border:1px solid var(--rule);border-radius:8px;margin-bottom:12px;padding:6px 4px}
td{border:0;padding:6px 12px}
td[data-label]::before{content:attr(data-label);display:block;font:600 .7rem/1 Helvetica,Arial,sans-serif;text-transform:uppercase;letter-spacing:.06em;color:var(--mut);margin-bottom:3px}
td[data-label=Lead]::before,td[data-label=Source]::before,td[data-label=Fit]::before,td.due::before{display:none}
td.agency{display:none}.title+.org{display:block}
td[data-label=Source]{color:var(--mut);font-size:.85rem}
.tools select{flex:1 1 140px}
}
</style></head>
<body><main>
<h1>{{title}}</h1>
<p class="meta">{{meta}}</p>
{{summary}}
<div class="tools">
<input id="q" type="search" placeholder="Filter by word: title, agency, tag" aria-label="Filter leads by word">
<select id="src" aria-label="Filter by source"><option value="">All sources</option>{{sources}}</select>
<select id="typ" aria-label="Filter by kind"><option value="">All kinds</option>{{types}}</select>
<span class="count" id="count" aria-live="polite"></span>
</div>
<table class="board" id="board"><thead><tr>
<th data-k="0"><button type="button">Fit</button></th><th data-k="1"><button type="button">Lead</button></th><th data-k="2" aria-sort="ascending"><button type="button">Due</button></th><th data-k="3"><button type="button">Agency</button></th><th data-k="4"><button type="button">Source</button></th>
</tr></thead><tbody>{{rows}}</tbody></table>
{{empty}}
{{rejected}}
<footer>Made by lead-hunter. Fit is the language model's confidence in the match, not a guarantee; due dates come from the source where it gives one. Each title links to the original public listing.</footer>
</main>
<script>
(function(){
var body=document.querySelector("#board tbody"),rows=[].slice.call(body.rows),
q=document.getElementById("q"),src=document.getElementById("src"),typ=document.getElementById("typ"),
count=document.getElementById("count");
function apply(){
var w=q.value.toLowerCase().trim(),n=0;
rows.forEach(function(r){
var ok=(!w||r.dataset.search.indexOf(w)>-1)&&(!src.value||r.dataset.source===src.value)&&(!typ.value||r.dataset.type===typ.value);
r.hidden=!ok;if(ok)n++;});
count.textContent=n+" of "+rows.length+" shown";}
[q,src,typ].forEach(function(el){el.addEventListener("input",apply);});
[].forEach.call(document.querySelectorAll("#board thead th"),function(th){
th.querySelector("button").addEventListener("click",function(){
var k=+th.dataset.k,cur=th.getAttribute("aria-sort"),asc=cur?cur!=="ascending":k!==0;
[].forEach.call(th.parentNode.children,function(o){o.removeAttribute("aria-sort");});
th.setAttribute("aria-sort",asc?"ascending":"descending");
rows.sort(function(a,b){var x=a.cells[k].dataset.sort,y=b.cells[k].dataset.sort,c;
if(k===0){c=parseFloat(x)-parseFloat(y);}else{c=x<y?-1:x>y?1:0;}
return asc?c:-c;});
rows.forEach(function(r){body.appendChild(r);});});});
apply();})();
</script></body></html>
"""
