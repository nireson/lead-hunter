"""End-to-end runs against the bundled synthetic fixtures. No network, no API key."""

from __future__ import annotations

from pathlib import Path

from conftest import DEMO_DIR, NOW
from leadhunter.config import load_config
from leadhunter.extract import ReplayExtractor
from leadhunter.fixtures import FixtureTransport
from leadhunter.http import PoliteClient
from leadhunter.models import LinkStatus
from leadhunter.pipeline import RunOptions, run_pipeline
from leadhunter.state import SeenStore


async def run_demo(tmp_path: Path, **options: object):
    config = load_config(DEMO_DIR / "config.yaml")
    transport = FixtureTransport.from_file(DEMO_DIR / "routes.json")
    extractor = ReplayExtractor.from_file(DEMO_DIR / "extractions.json")
    opts = RunOptions(output_path=tmp_path / "leads.xlsx", now=NOW, **options)  # type: ignore[arg-type]
    async with PoliteClient(config.http, transport=transport) as client:
        return await run_pipeline(config, client, extractor, opts), transport


async def test_demo_pipeline_funnel(tmp_path: Path) -> None:
    result, _ = await run_demo(tmp_path)
    s = result.summary

    assert s.errors == []
    assert s.raw_leads == 14
    assert s.after_prefilter == 12  # cross-post de-duplicated, "unpaid" excluded
    assert s.extracted == 11  # the discussion post is not an opportunity
    assert s.after_criteria == 8  # intern pay, onsite job, $49/hr top end dropped
    assert s.after_validation == 6  # 404 and redirect-to-careers dropped
    assert Path(s.output_path or "").exists()

    by_org = {lead.organization: lead for lead in result.leads}
    assert set(by_org) == {
        "The Harbor Ledger",
        "Civic Signal",
        "Granite State Wire",
        "Northwind Review",
        "Lantern Audio",
        "The Ledger Weekly",
    }
    assert by_org["Granite State Wire"].link_status is LinkStatus.ROBOTS
    assert by_org["The Ledger Weekly"].link_status is LinkStatus.UNVERIFIED
    assert by_org["The Harbor Ledger"].found_on == NOW.date()


async def test_robots_txt_is_respected_end_to_end(tmp_path: Path) -> None:
    _, transport = await run_demo(tmp_path)
    assert not any("/members/" in url for url in transport.requests)


async def test_seen_store_skips_leads_on_second_run(tmp_path: Path) -> None:
    store = SeenStore(tmp_path / "state.sqlite3")
    try:
        first, _ = await run_demo(tmp_path, seen_store=store)
        second, _ = await run_demo(tmp_path, seen_store=store)
    finally:
        store.close()
    assert first.summary.after_seen_filter == 12
    assert second.summary.after_seen_filter == 0
    assert second.leads == []


async def test_collect_only_skips_llm_and_export(tmp_path: Path) -> None:
    result, _ = await run_demo(tmp_path, collect_only=True)
    assert result.summary.extracted == 0
    assert result.summary.output_path is None
    assert len(result.raw_leads) == 12
