"""Title-only feed items, forecasts, rejection labels, config hints and CLI polish."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from click.testing import CliRunner
from openpyxl import load_workbook

from conftest import DEMO_DIR, NOW, make_client, make_raw
from leadhunter.cli import main
from leadhunter.config import (
    AppConfig,
    ConfigError,
    Criteria,
    LLMSettings,
    Profile,
    load_config,
    suggest,
)
from leadhunter.enrich import find_deadline, is_thin, posting_text, read_thin_posts
from leadhunter.extract import (
    TITLE_ONLY_CONFIDENCE,
    Extraction,
    ExtractionAborted,
    LLMExtractor,
    OpenAICompatExtractor,
    ReplayExtractor,
    extraction_to_lead,
)
from leadhunter.models import Lead, RawLead, Rejection
from leadhunter.pipeline import RunOptions, run_pipeline
from leadhunter.sources.rss import parse_feed

FEED = "https://bids.town.example/rss"
PAGE = "https://bids.town.example/page/trail-bid"
TRAIL_PAGE = """<html><body>
<nav>Home | Bids and RFPs | Calendar | Pay my bill | Report a pothole</nav>
<div class="menu">Column 1 Events Column 2 Parks</div>
<div role="main"><h1>Erie Trail Bid</h1>
<p>Bid/RFP Status:</p><p>Open - accepting bids and proposals</p>
<p>Bid/RFP Due Date:</p><p>Tuesday, August 18, 2026 - 7:00pm</p>
<p>Supporting documents: itb_trail.pdf</p></div>
<footer>111 North Broad Street | Office hours 8:30-4:30</footer>
</body></html>"""
TITLE_ONLY_FEED = f"""<?xml version="1.0"?><rss version="2.0"><channel><title>Bids</title>
<item><title>Erie Trail Bid</title><link>{PAGE}</link><description></description></item>
</channel></rss>"""


# --- reading the posting page ---------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Bid/RFP Due Date:\nTuesday, August 18, 2026 - 7:00pm", date(2026, 8, 18)),
        ("Proposals due December 18, 2026.", date(2026, 12, 18)),
        ("Closing Date: 12/04/2026", date(2026, 12, 4)),
        ("Deadline: 3 March 2027", date(2027, 3, 3)),
        ("Submissions close Jan. 5th, 2027", date(2027, 1, 5)),
        ("Posted August 1, 2026. Questions to the clerk.", None),
    ],
)
def test_find_deadline_reads_due_dates_after_a_label(text: str, expected: date | None) -> None:
    assert find_deadline(text) == expected


def test_posting_text_drops_menus_and_starts_at_the_title() -> None:
    text = posting_text(TRAIL_PAGE, "Erie Trail Bid")
    assert text.startswith("Erie Trail Bid")
    assert "Pay my bill" not in text and "Office hours" not in text
    assert "August 18, 2026" in text


def test_only_feed_items_with_almost_no_text_are_thin() -> None:
    assert is_thin(make_raw(text="Erie Trail Bid", title="Erie Trail Bid"))
    assert not is_thin(make_raw(text="Erie Trail Bid\n\n" + "Scope of work. " * 10))
    social = RawLead(source="M", source_type="mastodon", url="https://m.example/1", text="Hiring!")
    assert not is_thin(social)


def _replay(deadline: str | None = None) -> ReplayExtractor:
    return ReplayExtractor(
        {
            PAGE: {
                "is_opportunity": True,
                "work_fits": True,
                "title": "Erie Trail Bid",
                "organization": "Town of Example",
                "lead_type": "rfp",
                "url": PAGE,
                "deadline": deadline,
                "confidence": 0.85,
                "match_reason": "Trail construction for a site-work contractor.",
            }
        }
    )


def _config(**llm: Any) -> AppConfig:
    return AppConfig.model_validate(
        {
            "criteria": {"lookback_days": 30},
            "llm": llm,
            "state": {"path": None},
            "sources": [{"type": "rss", "name": "Town bids", "url": FEED}],
        }
    )


async def test_title_only_bid_is_dropped_by_the_due_date_on_its_page(tmp_path: Path) -> None:
    # The live case: a town feed with titles only, and a bid that closed months ago.
    client, transport = make_client(
        {
            FEED: {"body": TITLE_ONLY_FEED, "content_type": "application/rss+xml"},
            PAGE: {"body": TRAIL_PAGE},
        }
    )
    async with client:
        result = await run_pipeline(
            _config(), client, _replay(), RunOptions(output_path=tmp_path / "x.xlsx", now=NOW)
        )
    assert result.leads == []
    reasons = [r.reason for r in result.rejected]
    assert "deadline passed (2026-08-18, read from the posting page)" in reasons
    assert result.summary.thin_items == 1 and result.summary.thin_pages_read == 1
    assert result.summary.source_stats["Town bids"].undated == 1
    assert transport.requests.count(PAGE) == 1  # the link check didn't fetch it again


async def test_title_only_item_with_an_unreadable_page_is_marked(tmp_path: Path) -> None:
    client, _ = make_client(
        {
            FEED: {"body": TITLE_ONLY_FEED, "content_type": "application/rss+xml"},
            "https://bids.town.example/robots.txt": {"body": "User-agent: *\nDisallow: /page/"},
        }
    )
    async with client:
        result = await run_pipeline(
            _config(),
            client,
            _replay(),
            RunOptions(output_path=tmp_path / "x.xlsx", now=NOW, validate_links=False),
        )
    [lead] = result.leads
    assert lead.confidence == TITLE_ONLY_CONFIDENCE
    assert "Judged from the title only" in (lead.match_reason or "")
    assert any("judged from the title only" in e for e in result.summary.errors)


async def test_reading_thin_posts_can_be_turned_off(tmp_path: Path) -> None:
    client, transport = make_client(
        {
            FEED: {"body": TITLE_ONLY_FEED, "content_type": "application/rss+xml"},
            PAGE: {"body": TRAIL_PAGE},
        }
    )
    async with client:
        result = await run_pipeline(
            _config(read_thin_posts=False),
            client,
            _replay(),
            RunOptions(output_path=tmp_path / "x.xlsx", now=NOW, validate_links=False),
        )
    assert PAGE not in transport.requests
    assert result.summary.thin_items == 0


async def test_page_text_goes_to_the_model() -> None:
    client, _ = make_client({PAGE: {"body": TRAIL_PAGE}})
    raw = make_raw(url=PAGE, text="Erie Trail Bid", title="Erie Trail Bid")
    async with client:
        assert await read_thin_posts([raw], client) == (1, 1)
    assert raw.page_deadline == date(2026, 8, 18)
    message = LLMExtractor(LLMSettings(), Profile()).build_user_message([raw])
    assert '"posting_page_text": "Erie Trail Bid' in message


def test_model_deadline_wins_over_the_page() -> None:
    raw = make_raw(url=PAGE, text="Erie Trail Bid", title="Erie Trail Bid")
    raw.thin, raw.page_text, raw.page_deadline = True, "page", date(2026, 8, 18)
    item = Extraction(is_opportunity=True, title="Erie Trail Bid", deadline="2026-12-01")
    lead = extraction_to_lead(item, raw)
    assert isinstance(lead, Lead)
    assert lead.deadline == date(2026, 12, 1) and not lead.deadline_from_page


# --- forecasts and rejection labels ----------------------------------------------


def _grant_raw(status: str) -> RawLead:
    return RawLead(
        source="Grants.gov",
        source_type="grantsgov",
        url="https://www.grants.gov/search-results-detail/1",
        title="Media Projects",
        text=f"Media Projects\nAgency: NEH\nStatus: {status}\nClose date: 2027-01-15",
    )


def test_forecast_grants_are_kept_and_tagged_even_when_the_model_says_not_open() -> None:
    # What qwen3.5:9b answered for a live Grants.gov forecast.
    item = Extraction(
        is_opportunity=False,
        title="Media Projects",
        organization="NEH",
        lead_type="grant",
        match_reason="The status is 'forecast (not yet open)' so applications are not "
        "currently accepted.",
    )
    lead = extraction_to_lead(item, _grant_raw("forecast (not yet open)"))
    assert isinstance(lead, Lead)
    assert lead.tags[0] == "forecast"
    assert "Forecast: announced, not open for applications yet." in (lead.match_reason or "")


def test_closed_open_grants_are_still_rejected() -> None:
    item = Extraction(is_opportunity=False, match_reason="The program is closed.")
    result = extraction_to_lead(item, _grant_raw("open"))
    assert isinstance(result, Rejection)
    assert result.reason.startswith("not an open opportunity")


def test_wrong_kind_of_work_is_filed_under_that_heading() -> None:
    item = Extraction(
        is_opportunity=False,
        title="Growth hackers / affiliates",
        match_reason="This is a commission-only sales role; it does not involve producing videos.",
    )
    result = extraction_to_lead(item, make_raw())
    assert isinstance(result, Rejection)
    assert result.reason.startswith("not the kind of work you described: ")


def test_news_posts_stay_not_an_opening() -> None:
    item = Extraction(is_opportunity=False, match_reason="A news article about layoffs.")
    result = extraction_to_lead(item, make_raw())
    assert isinstance(result, Rejection)
    assert result.reason.startswith("not an open opportunity")


# --- config hints ---------------------------------------------------------------


def test_enum_values_get_did_you_mean_hints(tmp_path: Path) -> None:
    path = tmp_path / "c.yaml"
    path.write_text(
        "criteria:\n  lead_types: [contrac]\n"
        "sources:\n  - type: grantsgov\n    categories: [busines]\n"
    )
    with pytest.raises(ConfigError) as err:
        load_config(path)
    message = str(err.value)
    assert "'contrac' isn't allowed. Did you mean 'contract'?" in message
    assert "Did you mean 'business_and_commerce'?" in message


def test_suggest_prefers_a_unique_prefix() -> None:
    assert suggest("busines", ["business_and_commerce", "education"]) == "business_and_commerce"
    assert suggest("xyz", ["contract", "grant"]) is None


# --- feeds ----------------------------------------------------------------------


def test_untitled_and_empty_feed_items_are_reported() -> None:
    feed = """<?xml version="1.0"?><rss version="2.0"><channel><title>X</title>
<item><link>https://x.example/1</link><description>Paving bid for Main Street</description></item>
<item><title></title><link>https://x.example/2</link></item>
</channel></rss>"""
    warnings: list[str] = []
    leads = parse_feed(feed, "X", NOW - timedelta(days=7), warnings=warnings, now=NOW)
    assert [lead.title for lead in leads] == ["Paving bid for Main Street"]
    assert "X: skipped 1 item with no title and no text" in warnings
    assert "X: 1 item had no title; used the first line of the description" in warnings


# --- model list and CLI ---------------------------------------------------------


async def test_unknown_model_error_says_when_the_list_is_cut() -> None:
    models = {"data": [{"id": f"model-{i}:1b"} for i in range(12)]}
    settings = LLMSettings(
        provider="openai", model="nosuch:1b", base_url="http://localhost:11434/v1"
    )
    extractor = OpenAICompatExtractor(
        settings,
        Profile(),
        Criteria(),
        transport=httpx.MockTransport(lambda r: httpx.Response(200, json=models)),
    )
    with pytest.raises(ExtractionAborted, match=r"and 4 more; see `ollama list`"):
        await extractor.preflight()


def test_version_flag() -> None:
    result = CliRunner().invoke(main, ["--version"])
    assert result.exit_code == 0 and result.output.startswith("lead-hunter ")


def test_agency_demo_shows_page_reading_and_due_soon(tmp_path: Path) -> None:
    out = tmp_path / "agency.xlsx"
    result = CliRunner().invoke(main, ["demo", "--agency", "-o", str(out)])
    assert result.exit_code == 0, result.output
    wb = load_workbook(out)
    rejected = [row[1] for row in wb["Filtered out"].iter_rows(min_row=2, values_only=True)]
    assert "deadline passed (2026-10-30, read from the posting page)" in rejected
    leads = wb["All leads"]
    header = [c.value for c in leads[1]]
    rows = {leads.cell(r, 1).value: r for r in range(2, leads.max_row + 1)}
    gis = rows["ITB 2026-121: GIS map viewer for stormwater assets"]
    assert (
        "Details read from the posting page."
        in leads.cell(gis, header.index("Why it matched") + 1).value
    )
    rfq = rows["RFQ 2026-118: Website redesign and CMS migration"]
    due = leads.cell(rfq, header.index("Deadline") + 1)
    assert due.fill.fgColor.rgb.endswith("FFE0B2")
    overview = [c.value for c in wb["Overview"]["A"]]
    assert "Colour key" in overview and "Deadline soon" in overview


def test_town_bids_example_is_valid() -> None:
    config = load_config(Path(__file__).parent.parent / "examples" / "town-bids.yaml")
    assert config.llm.read_thin_posts
    assert config.enabled_sources[0].type == "rss"


def test_demo_config_still_loads() -> None:
    assert load_config(DEMO_DIR / "agency" / "config.yaml").sources
