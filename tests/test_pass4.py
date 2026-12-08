"""Project budgets, past deadlines, sort order, progress, preflight and workbook polish."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from click.testing import CliRunner
from openpyxl import load_workbook

from conftest import DEMO_DIR, NOW, make_lead, make_raw
from leadhunter.cli import main
from leadhunter.config import Criteria, LLMSettings, Profile, load_config
from leadhunter.export import RunInfo, sort_key, write_workbook
from leadhunter.extract import (
    PROJECT_BASIS,
    Extraction,
    ExtractionAborted,
    OpenAICompatExtractor,
    drop_org_prefix,
    extraction_to_lead,
    header_organization,
    normalize_pay,
)
from leadhunter.filters import meets_criteria
from leadhunter.fixtures import FixtureTransport
from leadhunter.http import PoliteClient
from leadhunter.models import Lead, LeadType, RawLead, Rejection, RunSummary
from leadhunter.pipeline import RunOptions, run_pipeline
from leadhunter.sources.rss import collect

# --- project budgets --------------------------------------------------------------


def test_project_budget_without_hours_is_not_an_hourly_rate() -> None:
    # What qwen3.5:9b returned for "Project budget $18,000, about 6 weeks".
    item = Extraction(
        is_opportunity=True,
        lead_type="contract",
        pay_text="$18,000",
        pay_min=18000,
        pay_max=18000,
        pay_currency="USD",
        pay_unit="piece",
        est_hours_per_piece=None,
    )
    pay = normalize_pay(item)
    assert pay.hourly_min is None and pay.hourly_max is None
    assert pay.basis == PROJECT_BASIS
    assert pay.amount == 18000
    assert pay.stated and pay.text == "$18,000"


def test_project_budget_with_model_hours_is_a_labeled_estimate() -> None:
    item = Extraction(
        is_opportunity=True,
        lead_type="contract",
        pay_text="Project budget $18,000, about 6 weeks",
        pay_min=18000,
        pay_max=18000,
        pay_unit="piece",
        est_hours_per_piece=180,
    )
    pay = normalize_pay(item)
    assert pay.hourly_max == 100
    assert pay.estimated
    assert pay.basis == "project budget / ~180 h (estimate)"


def test_project_budget_reads_hours_from_the_wording() -> None:
    item = Extraction(
        is_opportunity=True,
        lead_type="freelance",
        pay_text="$9,000 fixed price, ~120 h",
        pay_min=9000,
        pay_max=9000,
        pay_unit="piece",
    )
    assert normalize_pay(item).hourly_max == 75


def test_small_per_article_fee_still_uses_the_piece_estimate() -> None:
    item = Extraction(
        is_opportunity=True,
        lead_type="freelance",
        pay_text="$500 per article",
        pay_min=500,
        pay_max=500,
        pay_unit="piece",
    )
    pay = normalize_pay(item)
    assert pay.hourly_max == 62.5
    assert pay.basis == "per piece / ~8 h (default estimate)"


def test_large_article_fee_is_not_called_a_project_budget() -> None:
    item = Extraction(
        is_opportunity=True,
        lead_type="freelance",
        pay_text="$2,500 per feature",
        pay_min=2500,
        pay_max=2500,
        pay_unit="piece",
    )
    pay = normalize_pay(item)
    assert pay.basis is not None and pay.basis.startswith("per piece")


# --- deadlines ---------------------------------------------------------------------


def test_past_deadline_is_dropped_in_code() -> None:
    lead = make_lead(deadline=date(2026, 12, 1))
    ok, reason = meets_criteria(lead, Criteria(), today=date(2026, 12, 8))
    assert not ok
    assert reason == "deadline passed (2026-12-01)"


def test_deadline_today_or_later_is_kept() -> None:
    assert meets_criteria(make_lead(deadline=date(2026, 12, 8)), Criteria(), date(2026, 12, 8))[0]


def test_past_deadlines_can_be_kept() -> None:
    criteria = Criteria(drop_past_deadlines=False)
    assert meets_criteria(make_lead(deadline=date(2026, 1, 1)), criteria, date(2026, 12, 8))[0]


# --- sort order -----------------------------------------------------------------


def test_outlier_estimates_sort_after_real_rates_and_totals_by_deadline() -> None:
    real = make_lead(title="real", pay_stated=True, pay_hourly_min=110, pay_hourly_max=130)
    outlier = make_lead(
        title="outlier",
        pay_stated=True,
        pay_hourly_min=2250,
        pay_hourly_max=2250,
        pay_estimated=True,
    )
    soon = make_lead(title="soon", pay_stated=True, pay_amount=50000, deadline=date(2027, 1, 15))
    later_big = make_lead(
        title="later", pay_stated=True, pay_amount=275000, deadline=date(2027, 2, 3)
    )
    unknown = make_lead(title="unknown")
    ordered = sorted([unknown, later_big, outlier, soon, real], key=sort_key)
    assert [lead.title for lead in ordered] == ["real", "soon", "later", "outlier", "unknown"]


# --- HN headers -----------------------------------------------------------------


def test_dash_separated_header_drops_the_org_prefix() -> None:
    title = "Coders Collective [doc.] - Remote (US/EU) - Contract"
    assert drop_org_prefix(title, "Coders Collective") == "Remote (US/EU) - Contract"


def test_org_made_up_from_a_handle_gives_way_to_the_header() -> None:
    raw = RawLead(
        source="HN",
        source_type="hackernews",
        url="https://news.ycombinator.com/item?id=1",
        text="Coders Collective [doc.] - Remote (US/EU) - Contract\n"
        "For clients: https://directorofcoders.business\nDM t.me/directorcoder",
    )
    assert header_organization("Director of Coders", raw) == "Coders Collective"
    assert header_organization("Coders Collective", raw) == "Coders Collective"


def test_org_from_the_post_is_kept_for_other_sources() -> None:
    raw = make_raw(text="Acme - Remote - Contract")
    assert header_organization("Someone Else", raw) == "Someone Else"


def test_extraction_uses_header_org_for_hn() -> None:
    raw = RawLead(
        source="HN",
        source_type="hackernews",
        url="https://news.ycombinator.com/item?id=1",
        text="Coders Collective - Remote (US/EU) - Contract\nBuild things. t.me/directorcoder",
    )
    item = Extraction(
        is_opportunity=True,
        work_fits=True,
        title="Coders Collective - Remote (US/EU) - Contract",
        organization="Director of Coders",
        lead_type="contract",
        url=raw.url,
    )
    lead = extraction_to_lead(item, raw)
    assert isinstance(lead, Lead)
    assert lead.organization == "Coders Collective"
    assert lead.title == "Remote (US/EU) - Contract"


# --- RSS limit ------------------------------------------------------------------


async def test_rss_reports_items_cut_by_the_limit(tmp_path: Path) -> None:
    items = "".join(
        f"<item><title>Job {i}</title><link>https://jobs.example.org/{i}</link>"
        f"<pubDate>{(NOW - timedelta(hours=i)).strftime('%a, %d %b %Y %H:%M:%S GMT')}</pubDate>"
        "</item>"
        for i in range(12)
    )
    (tmp_path / "feed.xml").write_text(f"<rss><channel>{items}</channel></rss>")
    transport = FixtureTransport(
        {
            "https://jobs.example.org/feed": {
                "file": "feed.xml",
                "content_type": "application/rss+xml",
            }
        },
        tmp_path,
    )
    stats: dict[str, int] = {}
    from leadhunter.config import HttpSettings

    async with PoliteClient(HttpSettings(min_delay_seconds=0), transport=transport) as client:
        leads = await collect(
            "Feed",
            "https://jobs.example.org/feed",
            client,
            NOW - timedelta(days=14),
            limit=5,
            stats=stats,
        )
    assert len(leads) == 5
    assert stats["over_limit"] == 7


# --- preflight ------------------------------------------------------------------


def _extractor(handler: Any, model: str = "qwen3.5:9b") -> OpenAICompatExtractor:
    settings = LLMSettings(provider="openai", model=model, base_url="http://localhost:11434/v1")
    return OpenAICompatExtractor(
        settings, Profile(name="t"), Criteria(), transport=httpx.MockTransport(handler)
    )


async def test_preflight_rejects_a_model_the_server_does_not_have() -> None:
    models = {"data": [{"id": "qwen3.5:9b"}, {"id": "llama3.2:latest"}]}
    extractor = _extractor(lambda r: httpx.Response(200, json=models), model="nosuchmodel:1b")
    with pytest.raises(ExtractionAborted, match="ollama pull nosuchmodel:1b"):
        await extractor.preflight()


async def test_preflight_accepts_listed_and_latest_models() -> None:
    models = {"data": [{"id": "qwen3.5:9b"}, {"id": "llama3.2:latest"}]}
    await _extractor(lambda r: httpx.Response(200, json=models)).preflight()
    await _extractor(lambda r: httpx.Response(200, json=models), model="llama3.2").preflight()


async def test_preflight_ignores_servers_without_a_model_list() -> None:
    await _extractor(lambda r: httpx.Response(404, text="no")).preflight()


async def test_preflight_reports_a_dead_server() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(ExtractionAborted, match="ollama serve"):
        await _extractor(refuse).preflight()


async def test_dead_model_server_fails_before_any_source_is_fetched(tmp_path: Path) -> None:
    config = load_config(DEMO_DIR / "agency" / "config.yaml")
    transport = FixtureTransport.from_file(DEMO_DIR / "agency" / "routes.json")

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    extractor = _extractor(refuse)
    async with PoliteClient(config.http, transport=transport) as client:
        with pytest.raises(ExtractionAborted):
            await run_pipeline(
                config, client, extractor, RunOptions(output_path=tmp_path / "x.xlsx", now=NOW)
            )
    assert transport.requests == []


# --- progress -------------------------------------------------------------------


async def test_pipeline_reports_progress_with_batch_counts(tmp_path: Path) -> None:
    config = load_config(DEMO_DIR / "agency" / "config.yaml")
    transport = FixtureTransport.from_file(DEMO_DIR / "agency" / "routes.json")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "qwen3.5:9b"}]})
        body = {"choices": [{"message": {"content": '{"results": []}'}, "finish_reason": "stop"}]}
        return httpx.Response(200, json=body)

    extractor = _extractor(handler)
    messages: list[str] = []
    async with PoliteClient(config.http, transport=transport) as client:
        await run_pipeline(
            config,
            client,
            extractor,
            RunOptions(output_path=tmp_path / "x.xlsx", now=NOW, progress=messages.append),
        )
    assert messages[0] == "Collecting from 3 sources..."
    batches = [m for m in messages if m.startswith("Model: batch")]
    assert batches == ["Model: batch 1/2...", "Model: batch 2/2..."]


# --- workbook -------------------------------------------------------------------


def test_due_and_days_left_sit_after_organization_and_due_soon_is_highlighted(
    tmp_path: Path,
) -> None:
    today = date(2026, 11, 20)
    leads = [
        make_lead(
            title="Bid",
            lead_type=LeadType.RFP,
            deadline=today + timedelta(days=3),
            pay_text="$35,000",
            pay_stated=True,
            pay_amount=35000,
            pay_basis="award or contract value; no hourly rate",
        ),
        make_lead(title="Later", deadline=today + timedelta(days=30)),
    ]
    path = write_workbook(leads, tmp_path / "x.xlsx", info=RunInfo(generated=today))
    ws = load_workbook(path)["All leads"]
    header = [c.value for c in ws[1]]
    assert header[:4] == ["Title", "Organization", "Due", "Days left"]
    col = header.index("Due") + 1
    rows = {ws.cell(r, 1).value: r for r in range(2, ws.max_row + 1)}
    assert ws.cell(rows["Bid"], col).fill.fgColor.rgb.endswith("FFE0B2")
    assert ws.cell(rows["Bid"], col).number_format == "mmm d, yyyy"
    assert ws.cell(rows["Bid"], col + 1).value == 3
    assert ws.cell(rows["Bid"], col + 1).fill.fgColor.rgb.endswith("FFE0B2")
    assert ws.cell(rows["Later"], col + 1).value == 30
    assert not ws.cell(rows["Later"], col).fill.fgColor.rgb.endswith("FFE0B2")
    remote = header.index("Remote") + 1
    assert ws.cell(rows["Bid"], remote).value == "—"
    basis = header.index("How $/hr was figured") + 1
    assert ws.cell(rows["Bid"], basis).font.i


def test_filtered_out_rows_are_sized_and_marked(tmp_path: Path) -> None:
    rejected = [
        Rejection(stage="keywords", reason="contains excluded keyword 'unpaid'", title="A"),
        Rejection(
            stage="criteria",
            reason="pay $60/hr < $90/hr (post says: $60/hr for about 30 workflows, remote)",
            title="B",
            organization="Quarry Analytics",
        ),
    ]
    path = write_workbook([], tmp_path / "x.xlsx", info=RunInfo(rejected=rejected))
    ws = load_workbook(path)["Filtered out"]
    assert ws["D2"].value == "(not read)" and ws["D2"].font.i
    assert ws.row_dimensions[2].height and ws.row_dimensions[3].height
    assert ws["A3"].fill.fgColor.rgb.endswith("FFF2CC")  # criteria tint


def test_overview_explains_link_checks_and_sort_order(tmp_path: Path) -> None:
    summary = RunSummary(links_checked=True, after_validation=1, link_ok=1)
    path = write_workbook(
        [make_lead()], tmp_path / "x.xlsx", info=RunInfo(summary=summary, generated=NOW)
    )
    values = [c.value for row in load_workbook(path)["Overview"].iter_rows() for c in row]
    text = " ".join(str(v) for v in values if v)
    assert "Unverified" in text and "robots.txt" in text
    assert "Order: hourly rates" in text


def test_overview_says_when_links_were_not_checked(tmp_path: Path) -> None:
    summary = RunSummary(after_validation=1)
    path = write_workbook([make_lead()], tmp_path / "x.xlsx", info=RunInfo(summary=summary))
    labels = [c.value for c in load_workbook(path)["Overview"]["A"]]
    assert "Kept (links not checked)" in labels


# --- CLI ------------------------------------------------------------------------


def test_verbose_flag_works_after_the_subcommand() -> None:
    result = CliRunner().invoke(main, ["check-config", "-v", str(DEMO_DIR / "config.yaml")])
    assert result.exit_code == 0, result.output
    assert "Config OK" in result.output


def test_agency_demo_shows_the_deadline_filter(tmp_path: Path) -> None:
    out = tmp_path / "agency.xlsx"
    result = CliRunner().invoke(main, ["demo", "--agency", "-o", str(out)])
    assert result.exit_code == 0, result.output
    ws = load_workbook(out)["Filtered out"]
    reasons = [ws.cell(r, 2).value for r in range(2, ws.max_row + 1)]
    assert "deadline passed (2026-11-13)" in reasons
    leads = load_workbook(out)["All leads"]
    # The $18,000 project with ~180 h is a labeled estimate; no lead shows a runaway rate.
    header = [c.value for c in leads[1]]
    top = header.index("Max $/hr") + 1
    rates = [leads.cell(r, top).value for r in range(2, leads.max_row + 1)]
    assert max(r for r in rates if r is not None) <= 250
