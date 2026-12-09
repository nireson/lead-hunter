from __future__ import annotations

import re
from datetime import date
from pathlib import Path

import pytest
from click.testing import CliRunner

from conftest import make_lead
from leadhunter.cli import main
from leadhunter.models import Rejection, RunSummary, SourceStats
from leadhunter.report import render_html, write_html

TODAY = date(2026, 12, 8)
ROOT = Path(__file__).parent.parent


def _page(**kw) -> str:
    leads = [
        make_lead(
            title="Grounds maintenance",
            organization="VA",
            url="https://sam.gov/opp/1/view?utm_source=x",
            deadline=date(2026, 12, 9),
            deadline_from_source=True,
            match_reason="Directly matches grounds work.",
            confidence=0.95,
            source="SAM.gov",
        ),
        make_lead(title="Sidewalks", url="https://example.org/2", source="LA RAMP", confidence=0.5),
    ]
    rejected = [
        Rejection(
            stage="closed",
            reason="closed 2026-12-04, per source",
            title="Old",
            url="https://x.org/o",
        ),
        Rejection(stage="keywords", reason="none of this source's keywords appear", title="Off"),
        Rejection(stage="keywords", reason="none of this source's keywords appear", title="Off 2"),
    ]
    summary = RunSummary(
        raw_leads=5,
        source_stats={"SAM.gov": SourceStats(leads=3), "LA RAMP": SourceStats(leads=2)},
    )
    return render_html(leads, rejected, summary, title="Test board", generated=TODAY, **kw)


def test_board_shows_reasons_deadline_and_real_link() -> None:
    html = _page()
    assert "Directly matches grounds work." in html
    assert "taken from the source&#x27;s own due-date field" in html
    assert 'href="https://sam.gov/opp/1/view"' in html  # tracking stripped
    assert "Dec 9, 1 day" in html
    assert "95%" in html and "Strong" in html
    assert "No due date was found" in html  # the lead with no deadline says so


def test_summary_counts_by_source_and_drop_reasons() -> None:
    html = _page()
    assert "1 kept of 3" in html and "1 kept of 2" in html
    assert "<b>2</b> off topic" in html and "<b>1</b> closed" in html
    assert "closed 2026-12-04, per source" in html


def test_leads_are_ordered_soonest_due_first_and_page_is_self_contained() -> None:
    html = _page()
    assert html.index("Grounds maintenance") < html.index("Sidewalks")
    for banned in ("http://cdn", "https://cdn", "<script src", "<link "):
        assert banned not in html


def test_text_is_escaped_and_unsafe_links_are_not_clickable() -> None:
    lead = make_lead(
        title="<script>alert(1)</script>", url="javascript:alert(1)", organization='"><img src=x>'
    )
    html = render_html([lead], [], None, generated=TODAY)
    assert "<script>alert(1)" not in html
    assert "<img src=x>" not in html
    assert 'href="javascript' not in html


def test_contacts_are_scrubbed() -> None:
    lead = make_lead(match_reason="Email jane@example.com about it.")
    assert "jane@example.com" not in render_html([lead], [], None, generated=TODAY)


def test_empty_board_renders(tmp_path: Path) -> None:
    out = write_html(tmp_path / "a" / "b.html", [], [], None, generated=TODAY)
    assert "No open leads matched" in out.read_text()


def test_cli_html_flag_on_snapshot(tmp_path: Path) -> None:
    board = tmp_path / "board.html"
    result = CliRunner().invoke(
        main,
        [
            "run", "-c", str(ROOT / "examples/site-contractor.yaml"),
            "--from-snapshot", str(ROOT / "snapshots/2026-12-08"),
            "-o", str(tmp_path / "w.xlsx"), "--html", str(board),
        ],
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    html = board.read_text()
    assert "<b>8</b> open leads" in html
    assert "model: claude-haiku-5-5 answers recorded 2026-12-09" in html
    assert "closed 2026-12-04 15:00, per source" in html


def test_cli_html_rejects_collect_only(tmp_path: Path) -> None:
    result = CliRunner().invoke(
        main,
        ["run", "-c", str(ROOT / "examples/site-contractor.yaml"), "--collect-only",
         "--html", str(tmp_path / "b.html")],
    )  # fmt: skip
    assert result.exit_code != 0 and "--html needs a model run" in result.output


def test_header_sorts_are_real_buttons_and_kind_keeps_its_case() -> None:
    html = _page()
    assert html.count('<th data-k="') == 5 and html.count('<button type="button">') == 5
    lead = make_lead(title="X", url="https://example.org/3")
    from leadhunter.models import LeadType

    lead.lead_type = LeadType.RFP
    page = render_html([lead], [], None, title="T", generated=TODAY)
    assert f"Kind of opportunity: {LeadType.RFP.label}." in page


def test_funnel_counts_off_topic_dropped_at_collection() -> None:
    summary = RunSummary(raw_leads=5, source_stats={"A": SourceStats(leads=5, off_keywords=7)})
    page = render_html([], [], summary, title="T", generated=TODAY)
    assert "12 seen, 7 off topic dropped at collection" in page


# --- template filling, links and escaping ------------------------------------------------


def test_slot_text_is_not_rescanned_for_other_slots() -> None:
    """Text put into one {{slot}} must never be treated as another slot (F1)."""
    lead = make_lead(title="Reporter {{rejected}} tail", url="https://e.org/1")
    rej = [Rejection(stage="closed", reason="r", title="Old")]
    html = render_html([lead], rej, None, generated=TODAY)
    assert "Reporter {{rejected}} tail".lower() in html.lower()
    assert html.count('<details class="dropped">') == 1
    row = html[html.index('<tr data-search="') :].split(">", 1)[0]
    assert "<" not in row[len('<tr data-search="') :]


def test_source_name_that_looks_like_a_slot_stays_text() -> None:
    """A config source named {{rows}} must not pull feed markup into an attribute (F2)."""
    lead = make_lead(
        title="T", source="{{rows}}", url="https://e.org/1", match_reason='x" onclick="y'
    )
    html = render_html([lead], [], None, generated=TODAY)
    assert '<option value="{{rows}}">{{rows}}</option>' in html
    assert '<option value="<' not in html
    body = html.split("</style>", 1)[1].split("<script>", 1)[0]
    assert not any(
        "onclick=" in re.sub(r'"[^"]*"', '""', t) for t in re.findall(r"<[a-z][^>]*>", body)
    )


def test_unknown_slot_fails_loudly() -> None:
    from leadhunter import report

    with pytest.raises(KeyError):
        report._fill("<p>{{nope}}</p>", {"title": "x"})


def test_every_link_is_noopener_noreferrer() -> None:
    html = _page()
    anchors = re.findall(r"<a [^>]*>", html)
    assert anchors
    for tag in anchors:
        assert 'target="_blank"' in tag and 'rel="noopener noreferrer"' in tag, tag


@pytest.mark.parametrize(
    "bad",
    [
        "javascript:alert(1)",
        "JaVaScRiPt:alert(1)",
        "  javascript:alert(1)",
        "\tjava\nscript:alert(1)",
        "java\x00script:alert(1)",
        "\x01javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "DATA:text/html;base64,AAAA",
        "vbscript:msgbox(1)",
        " VBScript:msgbox(1)",
    ],
)
def test_dangerous_schemes_are_never_links(bad: str) -> None:
    lead = make_lead(title="Lead", url=bad)
    rej = [Rejection(stage="closed", reason="r", title="Old", url=bad)]
    html = render_html([lead], rej, None, generated=TODAY)
    assert "<a " not in html.split("<main>", 1)[1].split("<footer>", 1)[0]
    assert not re.search(r'href="[^"]*(?:script|data):', html, re.I)


def test_quotes_in_urls_and_titles_cannot_break_out_of_attributes() -> None:
    payload = "x\" onmouseover=\"alert(1)' autofocus='"
    lead = make_lead(
        title=payload, url=f"https://e.org/a?q={payload}", organization=payload, source=payload
    )
    rej = [
        Rejection(stage="closed", reason=payload, title=payload, url=f"https://e.org/b?q={payload}")
    ]
    html = render_html([lead], rej, None, title=payload, generated=TODAY)
    assert "&quot;" in html and "&#x27;" in html
    # No tag anywhere may carry an attribute the page did not put there.
    for tag in re.findall(r"<[a-zA-Z][^>]*>", html.split("<script>")[0].split("</style>")[1]):
        assert "onmouseover=" not in re.sub(r'"[^"]*"', '""', tag), tag
        assert " autofocus" not in re.sub(r'"[^"]*"', '""', tag), tag


def test_hostile_text_in_every_field_is_escaped_with_visible_result() -> None:
    evil = '<img src=x onerror=alert(1)> "q"'
    lead = make_lead(title="T", match_reason=evil, tags=[evil], organization="O")
    rej = [Rejection(stage="model", reason=evil, title=evil, organization=evil)]
    html = render_html([lead], rej, None, title=evil, generated=TODAY)
    assert "<img" not in html
    escaped = "&lt;img src=x onerror=alert(1)&gt; &quot;q&quot;"
    assert html.count(escaped) >= 5  # reason, tag line, rejection reason/title/org, page title


def test_page_script_never_writes_markup() -> None:
    script = _page().split("<script>", 1)[1].split("</script>", 1)[0]
    for banned in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "Function(",
    ):
        assert banned not in script


def test_page_is_self_contained() -> None:
    html = _page()
    assert " src=" not in html.lower()
    assert "@import" not in html and "url(" not in html.lower()
    for tag in re.findall(r"<(?:a|link|img|iframe|form)\b[^>]*>", html):
        if tag.startswith("<a "):
            assert 'class="listing"' in tag or "<a href=" in tag
        else:
            raise AssertionError(tag)
    hrefs = re.findall(r'href="([^"]*)"', html)
    listing_urls = {"https://sam.gov/opp/1/view", "https://example.org/2", "https://x.org/o"}
    assert set(hrefs) <= listing_urls
    assert re.search(r"https?://", re.sub(r'href="[^"]*"', "", html)) is None


def test_html_board_is_written_even_when_pipeline_returns_early(tmp_path: Path) -> None:
    """A run with nothing to send (no output_path) still replaces the stale board (F4)."""
    from leadhunter.cli import _write_board
    from leadhunter.config import load_config
    from leadhunter.pipeline import RunResult

    board = tmp_path / "board.html"
    board.write_text("STALE")
    config = load_config(ROOT / "examples/site-contractor.yaml")
    _write_board(RunResult(summary=RunSummary()), config, board, now=None)
    html = board.read_text()
    assert "STALE" not in html
    assert "No open leads matched" in html
