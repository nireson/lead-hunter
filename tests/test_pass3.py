"""Regression tests for problems found in live runs with a local 9B model, and the agency demo."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from unittest import mock

import pytest
from click.testing import CliRunner
from openpyxl import load_workbook

from conftest import DEMO_DIR, NOW, make_client, make_raw
from leadhunter.cli import main
from leadhunter.config import Criteria, load_config
from leadhunter.extract import (
    UNREAD_PAY,
    Extraction,
    ReplayExtractor,
    clean_reason,
    extraction_to_lead,
    normalize_pay,
    objects_only_to_logistics,
    read_amounts,
)
from leadhunter.filters import dedupe_raw, meets_criteria
from leadhunter.fixtures import FixtureTransport
from leadhunter.http import PoliteClient
from leadhunter.models import Lead, PayUnit, Rejection
from leadhunter.pipeline import OutputError, RunOptions, check_output_path, run_pipeline
from leadhunter.sources import grantsgov, mastodon, rss
from leadhunter.state import SeenStore
from leadhunter.text import clean_title

AGENCY_DIR = DEMO_DIR / "agency"

# --- pay the model copied but didn't put in numbers ---------------------------


@pytest.mark.parametrize(
    ("text", "unit", "expected"),
    [
        ("$1.50/word", "word", (1.5, 1.5)),
        ("$900 per piece", "piece", (900, 900)),
        ("$95,000 - $120,000/year", "year", (95000, 120000)),
        ("$120k-$190k", "unknown", (120000, 190000)),
        ("up to $100/hr", "hour", (None, 100)),
        ("from $60/hour", "hour", (60, None)),
    ],
)
def test_read_amounts(text: str, unit: str, expected: tuple) -> None:
    assert read_amounts(text) == expected


def test_pay_text_with_null_numbers_is_read_in_code() -> None:
    # qwen3.5:9b on the demo roundup: pay_text and unit set, pay_min/pay_max null.
    item = Extraction(
        is_opportunity=True, pay_text="$0.40/word", pay_unit="word", est_words_per_piece=1000
    )
    pay = normalize_pay(item)
    assert pay.stated and pay.text == "$0.40/word"
    assert round(pay.hourly_max or 0) == 40
    assert pay.basis is not None and "read from the pay wording" in pay.basis


def test_low_pay_read_from_text_is_dropped_not_kept_as_unknown() -> None:
    item = Extraction(
        is_opportunity=True,
        title="Call for pitches: health",
        organization="Cedar Health",
        confidence=0.9,
        pay_text="$0.40/word",
        pay_unit="word",
    )
    lead = extraction_to_lead(item, make_raw())
    assert isinstance(lead, Lead)
    ok, reason = meets_criteria(lead, Criteria(min_hourly_rate=50, include_unknown_pay=True))
    assert not ok and "pay $40/hr < $50/hr" in reason


def test_unit_is_guessed_from_the_wording_when_the_model_left_it_unknown() -> None:
    item = Extraction(is_opportunity=True, pay_text="USD 3,000/month")
    pay = normalize_pay(item)
    assert pay.unit is PayUnit.MONTH and round(pay.hourly_max or 0) == 17


def test_unreadable_amount_keeps_the_wording_and_says_so() -> None:
    pay = normalize_pay(Extraction(is_opportunity=True, pay_text="€500 per article"))
    assert pay.stated and pay.text == "€500 per article"
    assert pay.basis == UNREAD_PAY


# --- reasons written for the client --------------------------------------------


def test_prompt_labels_are_stripped_from_reasons() -> None:
    assert clean_reason("Included: Fits the profile.") == "Fits the profile."
    assert clean_reason("excluded:  restricted to NGOs") == "Restricted to NGOs"


def test_eligibility_rejection_is_not_called_a_closed_posting() -> None:
    item = Extraction(
        is_opportunity=False,
        title="Port grant",
        match_reason="Excluded: Restricted to non-profits/NGOs.",
    )
    result = extraction_to_lead(item, make_raw())
    assert isinstance(result, Rejection)
    assert result.reason == "you may not be eligible: Restricted to non-profits/NGOs."


def test_skills_fit_but_logistics_objection_is_left_to_the_criteria() -> None:
    # Live freelance-dev run: rejected on employment type and location despite the prompt.
    item = Extraction(
        is_opportunity=True,
        work_fits=False,
        title="Software Developer (Python / JavaScript)",
        organization="Odoo",
        lead_type="fulltime",
        confidence=0.9,
        match_reason="Fits Python skills but is a full-time staff role requiring relocation "
        "to Belgium",
    )
    lead = extraction_to_lead(item, make_raw())
    assert isinstance(lead, Lead)
    ok, reason = meets_criteria(lead, Criteria(lead_types=["contract"]))
    assert not ok and reason == "type Full-time not wanted"


@pytest.mark.parametrize(
    ("reason", "logistics_only"),
    [
        # qwen3.5:9b on the demo's onsite metro job: nothing about the work itself.
        ("This role requires onsite work and relocation, which may not fit remote or "
         "location-flexible preferences.", True),
        ("Full-time sales role; skills don't match.", False),
        ("Onsite warehouse job, unrelated to software.", False),
        ("Not a good fit: onsite role outside the field.", False),
        # Live agency run: sales roles whose reason also mentions pay or location.
        ("This is a pure sales role with no base pay or draw, which does not fit the user's "
         "need for engineering, data pipeline, or automation development work.", False),
        ("This is a sales founder role requiring local presence in Texas, which does not fit "
         "the user's need for remote engineering or automation work.", False),
    ],
)  # fmt: skip
def test_logistics_only_rejections(reason: str, logistics_only: bool) -> None:
    assert objects_only_to_logistics(reason) is logistics_only


def test_real_skills_mismatch_is_still_rejected() -> None:
    item = Extraction(
        is_opportunity=True, work_fits=False, match_reason="Sales role, not development."
    )
    result = extraction_to_lead(item, make_raw())
    assert isinstance(result, Rejection)
    assert result.reason.startswith("not the kind of work you described")


def test_org_prefix_is_dropped_from_hn_titles() -> None:
    item = Extraction(
        is_opportunity=True,
        title="Akademeia Technologies | Senior Full-Stack Engineer",
        organization="Akademeia Technologies",
    )
    lead = extraction_to_lead(item, make_raw())
    assert isinstance(lead, Lead) and lead.title == "Senior Full-Stack Engineer"


# --- sources ------------------------------------------------------------------


def test_mastodon_titles_rejoin_hashtags_and_bot_reposts_dedupe() -> None:
    status = {
        "created_at": "2026-11-19T10:00:00Z",
        "content": "<p>MongoDB is hiring Senior Software Engineer</p><p>🔧 <a>#<span>golang"
        "</span></a></p>",
        "account": {"acct": "jobbot@example.social"},
    }
    leads = mastodon.parse_statuses(
        [
            {**status, "url": "https://example.social/1"},
            {**status, "url": "https://example.social/2"},
        ],
        "Mastodon",
        NOW - timedelta(days=14),
    )
    assert leads[0].title == "MongoDB is hiring Senior Software Engineer"
    assert "#golang" in leads[0].text
    assert len(dedupe_raw(leads)) == 1


def test_clean_title_collapses_whitespace() -> None:
    assert clean_title("Role\n🔧\n#\ngolang\n\n#\njava") == "Role 🔧 #golang #java"


def test_grants_placeholder_award_floor_is_dropped() -> None:
    hit = {"id": "1", "title": "Build to Scale", "openDate": "11/18/2026"}
    details = {"1": {"synopsis": {"awardFloor": "1", "awardCeiling": "7000000"}}}
    (lead,) = grantsgov.parse_hits([hit], "G", NOW - timedelta(days=30), details=details)
    assert "Award: up to $7,000,000" in lead.text
    assert "$1 to" not in lead.text


async def test_html_page_is_detected_from_the_body_not_only_the_header() -> None:
    client, _ = make_client(
        {
            "https://x.example/feed.rss": {
                "body": "<!doctype html><html><body>Login</body></html>",
                "content_type": "application/rss+xml",
            }
        }
    )
    async with client:
        with pytest.raises(ValueError, match="returned an HTML page"):
            await rss.collect("Feed", "https://x.example/feed.rss", client, NOW - timedelta(days=7))


# --- pipeline -----------------------------------------------------------------


async def _run(tmp_path: Path, out: Path, store: SeenStore | None = None, **config_updates):
    config = load_config(DEMO_DIR / "config.yaml")
    for key, value in config_updates.items():
        setattr(config.llm, key, value)
    transport = FixtureTransport.from_file(DEMO_DIR / "routes.json")
    extractor = ReplayExtractor.from_file(DEMO_DIR / "extractions.json")
    async with PoliteClient(config.http, transport=transport) as client:
        return await run_pipeline(
            config, client, extractor, RunOptions(output_path=out, now=NOW, seen_store=store)
        )


async def test_failed_export_does_not_mark_posts_seen(tmp_path: Path) -> None:
    store = SeenStore(tmp_path / "state.sqlite3")
    try:
        with (
            mock.patch("leadhunter.pipeline.write_workbook", side_effect=OSError(28, "No space")),
            pytest.raises(OutputError, match="Nothing was marked as seen"),
        ):
            await _run(tmp_path, tmp_path / "a.xlsx", store)
        second = await _run(tmp_path, tmp_path / "b.xlsx", store)
    finally:
        store.close()
    assert second.summary.after_seen_filter == 12
    assert len(second.leads) == 8


def test_output_path_is_checked_before_any_work(tmp_path: Path) -> None:
    with pytest.raises(OutputError, match=r"must end in \.xlsx"):
        check_output_path(tmp_path / "leads.csv")
    blocked = tmp_path / "file"
    blocked.write_text("not a folder")
    with pytest.raises(OutputError, match="can't create the folder"):
        check_output_path(blocked / "sub" / "leads.xlsx")


def test_unwritable_output_is_a_one_line_cli_error(tmp_path: Path) -> None:
    blocked = tmp_path / "file"
    blocked.write_text("x")
    result = CliRunner().invoke(main, ["demo", "-o", str(blocked / "x.xlsx")])
    assert result.exit_code == 1
    assert "Error: can't create the folder" in result.output
    assert "Traceback" not in result.output


async def test_items_over_the_cap_wait_for_the_next_run(tmp_path: Path) -> None:
    store = SeenStore(tmp_path / "state.sqlite3")
    try:
        first = await _run(tmp_path, tmp_path / "a.xlsx", store, max_items_per_run=5)
        second = await _run(tmp_path, tmp_path / "b.xlsx", store, max_items_per_run=5)
    finally:
        store.close()
    assert any("7 older item(s) were held" in e for e in first.summary.errors)
    assert second.summary.after_seen_filter == 7  # the held items are still unseen


# --- agency demo and workbook ---------------------------------------------------


def test_agency_demo_runs_offline(tmp_path: Path) -> None:
    out = tmp_path / "agency.xlsx"
    result = CliRunner().invoke(main, ["demo", "--agency", "-o", str(out)])
    assert result.exit_code == 0, result.output
    assert "7 leads kept. 6 rows on the 'Filtered out' sheet" in result.output

    wb = load_workbook(out)
    overview = wb["Overview"]
    assert overview["A4"].value == "Top leads"
    assert overview["A5"].hyperlink is not None
    assert wb["Overview"].sheet_properties.tabColor.rgb.endswith("1F3A5F")

    leads = wb["All leads"]
    header = [c.value for c in leads[1]]
    rows = {r[0]: dict(zip(header, r, strict=False)) for r in leads.iter_rows(2, values_only=True)}
    grant = rows["Digital Tools for Main Street Businesses"]
    assert grant["Type"] == "Grant" and grant["Min $/hr"] is None
    assert grant["How $/hr was figured"] == "award or contract value; no hourly rate"
    assert (
        "Contract data engineer, 3-6 months | Remote (US) | $110-130/hr" in rows
    )  # org prefix gone
    reasons = [r[1] for r in wb["Filtered out"].iter_rows(2, values_only=True)]
    assert any(r.startswith("you may not be eligible") for r in reasons)
    assert any("home page" in r for r in reasons)
    assert not any("Excluded:" in r or "Included:" in r for r in reasons)


def test_agency_demo_config_is_valid_and_matches_example_shape() -> None:
    config = load_config(AGENCY_DIR / "config.yaml")
    assert {s.type for s in config.sources} == {"grantsgov", "rss", "hackernews"}
