from __future__ import annotations

from datetime import date
from pathlib import Path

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
    assert "<b>9</b> open leads" in html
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
