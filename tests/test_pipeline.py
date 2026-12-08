"""End-to-end runs against the bundled synthetic fixtures. No network, no API key."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from openpyxl import load_workbook

from conftest import DEMO_DIR, NOW
from leadhunter.config import load_config
from leadhunter.extract import ReplayExtractor
from leadhunter.fixtures import FixtureTransport
from leadhunter.http import PoliteClient
from leadhunter.models import LinkStatus, RawLead
from leadhunter.pipeline import RunOptions, run_pipeline, unused_path
from leadhunter.state import SeenStore, config_scope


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
    # 11 single posts minus the discussion post, plus 4 calls from one roundup issue
    assert s.extracted == 14
    assert s.after_criteria == 10  # intern pay, onsite job, $49/hr top end, $40/hr est. dropped
    assert s.after_validation == 8  # 404 and redirect-to-careers dropped
    assert Path(s.output_path or "").exists()

    by_org = {lead.organization: lead for lead in result.leads}
    assert set(by_org) == {
        "The Harbor Ledger",
        "Civic Signal",
        "Granite State Wire",
        "Northwind Review",
        "Atlas Travel Quarterly",
        "Copperline Magazine",
        "Lantern Audio",
        "The Ledger Weekly",
    }
    assert by_org["Northwind Review"].pay_estimated
    assert round(by_org["Northwind Review"].pay_hourly_max or 0) == 83

    stages = Counter(r.stage for r in result.rejected)
    assert stages == {"keywords": 1, "duplicate": 1, "model": 1, "criteria": 4, "link check": 2}
    reasons = " | ".join(r.reason for r in result.rejected)
    assert "pay $16/hr < $50/hr" in reasons
    assert "dead link (HTTP 404)" in reasons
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


async def test_configs_sharing_a_source_each_read_every_post(tmp_path: Path) -> None:
    config = load_config(DEMO_DIR / "config.yaml")
    other = config.model_copy(deep=True)
    other.profile.description = "Contract work for a small agency."
    path = tmp_path / "state.sqlite3"
    assert config_scope(config) != config_scope(other)
    assert config_scope(config) == config_scope(load_config(DEMO_DIR / "config.yaml"))

    first = SeenStore(path, config_scope(config))
    try:
        await run_demo(tmp_path, seen_store=first)
    finally:
        first.close()
    second = SeenStore(path, config_scope(other))
    try:
        result, _ = await run_demo(tmp_path, seen_store=second)
    finally:
        second.close()
    assert result.summary.after_seen_filter == 12


async def test_collect_only_skips_llm_and_export(tmp_path: Path) -> None:
    result, _ = await run_demo(tmp_path, collect_only=True)
    assert result.summary.extracted == 0
    assert result.summary.output_path is None
    assert len(result.raw_leads) == 12


class FailingExtractor(ReplayExtractor):
    """Every batch fails, like a network blip or an invalid-JSON reply."""

    async def extract(self, leads: list[RawLead]) -> list:  # type: ignore[override]
        self.failures.append(f"LLM batch of {len(leads)} item(s) failed: connection reset.")
        return []


async def test_failed_extraction_does_not_mark_leads_seen(tmp_path: Path) -> None:
    config = load_config(DEMO_DIR / "config.yaml")
    transport = FixtureTransport.from_file(DEMO_DIR / "routes.json")
    store = SeenStore(tmp_path / "state.sqlite3")
    try:
        async with PoliteClient(config.http, transport=transport) as client:
            opts = RunOptions(output_path=tmp_path / "a.xlsx", now=NOW, seen_store=store)
            first = await run_pipeline(config, client, FailingExtractor({}), opts)
        assert first.summary.failed_batches == 1
        assert any("connection reset" in e for e in first.summary.errors)
        second, _ = await run_demo(tmp_path, seen_store=store)
    finally:
        store.close()
    assert second.summary.after_seen_filter == 12  # nothing was lost


def test_unused_path_never_overwrites(tmp_path: Path) -> None:
    target = tmp_path / "leads-2026-11-20.xlsx"
    assert unused_path(target) == target
    target.write_bytes(b"x")
    assert unused_path(target).name == "leads-2026-11-20-2.xlsx"
    (tmp_path / "leads-2026-11-20-2.xlsx").write_bytes(b"x")
    assert unused_path(target).name == "leads-2026-11-20-3.xlsx"


async def test_workbook_has_overview_first_and_filtered_out_sheet(tmp_path: Path) -> None:
    result, _ = await run_demo(tmp_path)
    wb = load_workbook(result.summary.output_path or "")
    assert wb.sheetnames == [
        "Overview",
        "All leads",
        "Pay stated",
        "Pay not stated",
        "Filtered out",
    ]
    assert wb.active is not None and wb.active.title == "Overview"
    overview = [c for row in wb["Overview"].iter_rows(values_only=True) for c in row if c]
    assert "Minimum pay" in overview and "$50/hr" in overview
    assert "Collected from sources" in overview
    filtered = list(wb["Filtered out"].iter_rows(min_row=2, values_only=True))
    assert len(filtered) == len(result.rejected) == 9


async def test_explicit_output_path_is_never_overwritten(tmp_path: Path) -> None:
    first, _ = await run_demo(tmp_path)
    second, _ = await run_demo(tmp_path)
    assert Path(first.summary.output_path or "").name == "leads.xlsx"
    assert Path(second.summary.output_path or "").name == "leads-2.xlsx"
    replaced, _ = await run_demo(tmp_path, overwrite=True)  # the demo command's behavior
    assert Path(replaced.summary.output_path or "").name == "leads.xlsx"
