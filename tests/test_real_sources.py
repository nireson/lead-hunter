"""Bid and grant sources, tested on small excerpts of real public data (2026-12-08).

The fixtures in tests/fixtures/real/ were cut from the SAM.gov Contract
Opportunities extract (GSA), NYC City Record Online (DCAS), LA RAMP open bids
(City of Los Angeles) and the Grants.gov API, with contact fields removed and
contact details scrubbed. See SOURCES.md.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from conftest import make_client
from leadhunter import filters
from leadhunter.config import (
    Criteria,
    LARampSource,
    NYCCityRecordSource,
    SamGovSource,
)
from leadhunter.models import Rejection
from leadhunter.sources import collect_from, grantsgov, samgov, socrata

REAL = Path(__file__).parent / "fixtures" / "real"
# The snapshot day: 2026-12-08, 17:40 Eastern.
NOW = datetime(2026, 12, 8, 22, 40, tzinfo=UTC)


def sam_source(**kw) -> SamGovSource:
    return SamGovSource(type="samgov", file=str(REAL / "samgov-extract-sample.csv"), **kw)


def sam_leads(source: SamGovSource, days: int = 60, stats: dict | None = None):
    return samgov.parse_file(
        REAL / "samgov-extract-sample.csv", source, NOW - timedelta(days=days), stats=stats
    )


# --- SAM.gov ---------------------------------------------------------------------


def test_samgov_reads_extract_rows_with_structured_due_dates() -> None:
    leads = sam_leads(sam_source(naics=["561730"], states=["CA"]))
    titles = [lead.title for lead in leads]
    assert "NWS WFO Hanford (HNX) Landscaping Services" in titles
    hanford = next(lead for lead in leads if lead.title.startswith("NWS WFO Hanford"))
    assert hanford.source_type == "samgov"
    assert hanford.url == "https://sam.gov/opp/27db818b21714067a4b3de6649b18404/view"
    assert hanford.due_date == date(2026, 12, 15)
    assert hanford.due_at == datetime.fromisoformat("2026-12-15T12:00:00-08:00")
    assert hanford.solicitation_id == "1-1305M327Q0055"
    assert "Responses due: 2026-12-15 12:00" in hanford.text
    assert "Place of performance:" in hanford.text
    # Newest first.
    posted = [lead.published_at for lead in leads]
    assert posted == sorted(posted, reverse=True)


def test_samgov_filters_naics_prefix_state_and_notice_type() -> None:
    # Award notices are no longer open, even when BaseType says solicitation.
    video = sam_leads(sam_source(naics=["5418", "512110"]))
    assert {lead.title for lead in video} == {
        "DTRA DOCUSERIES",
        "Veteran Outreach Advertising Service",
    }
    assert not any("Multiple Award" in (lead.title or "") for lead in video)
    # A state filter keeps California only; sources-sought only when asked for.
    ca = sam_leads(sam_source(naics=["561730"], states=["CA"]))
    assert all("CA" in lead.text for lead in ca)
    assert not any(lead.title.startswith("SOURCES SOUGHT") for lead in ca)
    with_ss = sam_leads(
        sam_source(naics=["561730"], states=["CA"], notice_types=["sources_sought"]), days=400
    )
    assert [lead.title[:20] for lead in with_ss] == ["SOURCES SOUGHT NOTIC"]


def test_samgov_counts_rows_outside_lookback() -> None:
    stats: dict[str, int] = {}
    leads = sam_leads(sam_source(naics=["561730"], states=["CA"]), days=10, stats=stats)
    assert all(lead.published_at >= NOW - timedelta(days=10) for lead in leads)
    assert stats["too_old"] >= 1


def test_samgov_config_validates_codes() -> None:
    with pytest.raises(ValueError, match="NAICS"):
        SamGovSource(type="samgov", naics=["landscaping"])
    with pytest.raises(ValueError, match="state"):
        SamGovSource(type="samgov", states=["California"])
    with pytest.raises(ValueError, match="sources_sought"):
        SamGovSource(type="samgov", notice_types=["sources sought notice"])


async def test_samgov_download_through_offline_client_is_not_cached(tmp_path: Path) -> None:
    csv_bytes = (REAL / "samgov-extract-sample.csv").read_bytes()
    source = SamGovSource(
        type="samgov", naics=["561730"], states=["CA"], cache_dir=str(tmp_path / "cache")
    )
    client, transport = make_client({source.url: {"body": ""}})
    transport.routes[source.url] = {"file": "real/samgov-extract-sample.csv"}
    async with client:
        result = await collect_from(source, client, NOW - timedelta(days=30))
    assert not result.errors
    assert result.leads
    assert csv_bytes  # sanity: the fixture is there
    assert not (tmp_path / "cache").exists()  # a replayed file never becomes the cache


# --- NYC and LA open data ------------------------------------------------------------


def nyc_rows() -> list[dict]:
    return json.loads((REAL / "nyc-cityrecord-sample.json").read_text(encoding="utf-8"))


def la_rows() -> list[dict]:
    return json.loads((REAL / "la-ramp-sample.json").read_text(encoding="utf-8"))


def test_nyc_city_record_rows_become_leads_with_due_dates_in_new_york_time() -> None:
    source = NYCCityRecordSource(type="nyc_city_record")
    leads = socrata.parse_nyc(nyc_rows(), source, NOW - timedelta(days=90))
    asphalt = next(lead for lead in leads if "Hot Asphalt" in (lead.title or ""))
    assert asphalt.url.startswith("https://a856-cityrecord.nyc.gov/RequestDetail/")
    assert asphalt.due_at is not None and asphalt.due_at.tzinfo is not None
    assert str(asphalt.due_at.tzinfo) == "America/New_York"
    assert "Agency:" in asphalt.text and "(City of New York)" in asphalt.text
    # City Record's \x1a stands in for a curly apostrophe; it must not reach a workbook.
    assert not any("\x1a" in lead.text for lead in leads)


def test_nyc_categories_filter() -> None:
    source = NYCCityRecordSource(type="nyc_city_record", categories=["Goods"])
    leads = socrata.parse_nyc(nyc_rows(), source, NOW - timedelta(days=90))
    assert leads and all("Category: Goods" in lead.text for lead in leads)


def test_nyc_query_never_asks_for_contact_columns() -> None:
    params = socrata.nyc_params(NYCCityRecordSource(type="nyc_city_record"), NOW)
    assert "contact" not in params["$select"] and "email" not in params["$select"]
    assert "start_date >= '2026-12-08T00:00:00'" in params["$where"]


def test_la_ramp_close_dates_are_read_in_los_angeles_time() -> None:
    source = LARampSource(type="la_ramp")
    leads = socrata.parse_la(la_rows(), source, NOW - timedelta(days=30))
    media = next(lead for lead in leads if "Strategic Media" in (lead.title or ""))
    # RAMP stores 2026-12-08T23:00 UTC: 3 pm in Los Angeles, the same day.
    assert media.due_date == date(2026, 12, 8)
    assert "Responses due: 2026-12-08 15:00 PT" in media.text
    assert media.url.startswith("https://www.rampla.org/")
    # The list holds only open bids, so an old posting date doesn't drop one.
    assert all(lead.open_listing for lead in leads)


def test_la_ramp_categories_and_departments() -> None:
    source = LARampSource(type="la_ramp", categories=["personal services"])
    titles = [lead.title for lead in socrata.parse_la(la_rows(), source, NOW)]
    assert len(titles) == 4 and all("POWER SUPPLIES" not in t for t in titles)
    source = LARampSource(type="la_ramp", departments=["Port of Long Beach"])
    assert len(socrata.parse_la(la_rows(), source, NOW)) == 1


async def test_source_keywords_drop_before_the_model_and_say_so() -> None:
    source = LARampSource(type="la_ramp", keywords=["landscape", "street sweeping"])
    client, transport = make_client({})
    transport.routes[socrata.LA_URL] = {"file": "real/la-ramp-sample.json"}
    async with client:
        result = await collect_from(source, client, NOW)
    assert sorted(lead.title[:10] for lead in result.leads) == ["BRC0000470", "BRC0000478"]
    assert {r.reason for r in result.rejected} == {"none of this source's keywords appear"}
    assert len(result.rejected) == 3


# --- Grants.gov dates ------------------------------------------------------------------


def grant_hits() -> list[dict]:
    body = json.loads((REAL / "grantsgov-arts-sample.json").read_text(encoding="utf-8"))
    return body["data"]["oppHits"]


def test_grantsgov_2099_close_date_is_open_ended_not_a_deadline() -> None:
    leads = grantsgov.parse_hits(grant_hits(), "Grants.gov", NOW - timedelta(days=3650))
    sentinel = [lead for lead in leads if "Presentation at International" in (lead.title or "")]
    assert sentinel
    for lead in sentinel:
        assert lead.open_ended
        assert lead.due_date is None
        assert "2099" not in lead.text
        assert "open-ended" in lead.text
    humanities = next(lead for lead in leads if lead.title == "Public Humanities Projects")
    assert humanities.due_date == date(2026, 12, 16)
    assert humanities.solicitation_id


def test_stale_grant_forecasts_are_dropped_before_the_model() -> None:
    leads = grantsgov.parse_hits(grant_hits(), "Grants.gov", NOW - timedelta(days=3650))
    rejected: list[Rejection] = []
    criteria = Criteria(lookback_days=3650)
    kept = filters.prefilter(leads, criteria, NOW - timedelta(days=3650), rejected, now=NOW)
    stale = [r for r in rejected if r.reason.startswith("stale forecast")]
    # Eight forecasts were announced between 2019 and 2025 and never opened.
    assert len(stale) == 8
    assert all(r.stage == "closed" for r in stale)
    assert any(r.reason.startswith("stale forecast: announced 2019-12-02") for r in stale)
    # This year's forecasts (NEH Media Projects, posted 11/25/2026) stay.
    assert "Media Projects" in [lead.title for lead in kept]
    # So does a grant closing next week, and Collections Stewardship (closes 12/15).
    assert "Public Humanities Projects" in [lead.title for lead in kept]


# --- before the model: closed, reposts ------------------------------------------------


def test_past_due_notices_are_dropped_before_the_model_with_the_source_date() -> None:
    leads = sam_leads(sam_source(naics=["512110", "5418"]))
    rejected: list[Rejection] = []
    kept = filters.prefilter(leads, Criteria(), NOW - timedelta(days=60), rejected, now=NOW)
    assert [lead.title for lead in kept] == ["Veteran Outreach Advertising Service"]
    reasons = {r.reason for r in rejected}
    assert "closed 2026-12-04 17:00, per source" in reasons  # DTRA DOCUSERIES
    assert all(r.stage == "closed" for r in rejected)


def test_due_later_today_is_still_open() -> None:
    leads = socrata.parse_la(la_rows(), LARampSource(type="la_ramp"), NOW)
    media = next(lead for lead in leads if "Strategic Media" in (lead.title or ""))
    assert filters.prefilter([media], Criteria(), NOW, [], now=NOW) == [media]
    late = NOW + timedelta(hours=1)  # after 3 pm Pacific
    rejected: list[Rejection] = []
    assert filters.prefilter([media], Criteria(), NOW, rejected, now=late) == []
    assert rejected[0].reason == "closed 2026-12-08 23:00, per source"


def test_past_due_kept_when_drop_past_deadlines_is_off() -> None:
    leads = sam_leads(sam_source(naics=["512110"]))
    criteria = Criteria(drop_past_deadlines=False)
    assert filters.prefilter(leads, criteria, NOW - timedelta(days=60), [], now=NOW) == leads


def test_sam_amendments_collapse_to_the_newest_notice() -> None:
    types = ["solicitation", "combined_synopsis", "sources_sought"]
    leads = sam_leads(sam_source(naics=["512110"], notice_types=types))
    assert [lead.title for lead in leads].count("DTRA DOCUSERIES") == 3
    rejected: list[Rejection] = []
    out = filters.collapse_reposts(leads, rejected)
    dtra = [lead for lead in out if lead.title == "DTRA DOCUSERIES"]
    assert len(dtra) == 1
    assert dtra[0].due_date == date(2026, 12, 4)  # the newest notice's date wins
    assert len(rejected) == 2
    assert {r.stage for r in rejected} == {"repost"}
    assert "HDTRA127R0011" in rejected[0].reason and "posted 2026-11-30" in rejected[0].reason


def test_republished_sam_number_and_reworded_title_still_collapse() -> None:
    leads = sam_leads(sam_source(naics=["561730"], states=["CA"]))
    hanford = [lead for lead in leads if "HNX" in (lead.title or "")]
    assert len(hanford) == 2
    out = filters.collapse_reposts(hanford, [])
    assert [lead.solicitation_id for lead in out] == ["1-1305M327Q0055"]


def test_nyc_reposts_collapse_but_reused_pins_do_not() -> None:
    leads = socrata.parse_nyc(
        nyc_rows(), NYCCityRecordSource(type="nyc_city_record"), NOW - timedelta(days=150)
    )
    rejected: list[Rejection] = []
    out = filters.collapse_reposts(leads, rejected)
    titles = [lead.title for lead in out]
    # PIN 004202700003 was posted on 2026-08-18 and again on 2026-09-29 with a new due
    # date: one lead, carrying the later date.
    mapping = [lead for lead in out if "Stakeholder Mapping" in (lead.title or "")]
    assert len(mapping) == 1
    assert mapping[0].due_date == date(2026, 10, 30)
    assert [r.stage for r in rejected] == ["repost"]
    assert "004202700003" in rejected[0].reason
    # PIN 26202503 was used for two different H+H renovations: both stay.
    assert any("Loading Dock" in t for t in titles)
    assert any("LINAC" in t for t in titles)
    # So was "22202201- ENY- ADA-".
    assert any("Jacobi_MDF" in t for t in titles)
    assert any("Gotham" in t for t in titles)
    # Three floor-tile extensions in three neighborhoods are three bids.
    assert len([t for t in titles if "Floor" in t]) == 3


def test_base_title_strips_repost_prefixes() -> None:
    assert filters.base_title("Bid Extension: Bid Extension #2: SMD_PS_RFP 528414") == (
        "smd ps rfp 528414"
    )
    assert filters.base_title("Correction: Hunter College North Building Roof") == (
        "hunter college north building roof"
    )
    assert filters.base_title("Z1DZ--Project No. 640A0-27-104, Replace Roof") == (
        "project no 640a0 27 104 replace roof"
    )


def test_feed_items_pass_through_collapse_untouched() -> None:
    from conftest import make_raw

    feed = [make_raw(url=f"https://x.example/{i}", title="Request for Proposals") for i in (1, 2)]
    assert filters.collapse_reposts(feed, []) == feed


def test_same_title_with_unrelated_numbers_stays_separate() -> None:
    leads = sam_leads(sam_source(naics=["561730"], states=["CA"]), days=400)
    riverside = [lead for lead in leads if "Riverside" in (lead.title or "")]
    # Four amendments numbered ...12 to ...15 fold into one; the February sources-sought
    # notice has another title, so it stays apart.
    out = filters.collapse_reposts(riverside, [])
    assert len(out) == 1
    other = riverside[0].model_copy(update={"solicitation_id": "36C24726Q0104", "url": "u"})
    assert len(filters.collapse_reposts([riverside[0], other], [])) == 2
    assert filters.related_ids("36c78626r501200015", "36c78626r501200012")
    assert not filters.related_ids("36c78626r501200015", "36c24726q0104")
