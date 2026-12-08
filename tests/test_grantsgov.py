"""Grants.gov source, against a mock API. Payloads are synthetic."""

from __future__ import annotations

import json
from datetime import timedelta
from typing import Any

import httpx
import pytest

from conftest import NOW
from leadhunter.config import ConfigError, GrantsGovSource, HttpSettings, load_config
from leadhunter.http import PoliteClient
from leadhunter.sources import collect_from
from leadhunter.sources.grantsgov import search_payload

CUTOFF = NOW - timedelta(days=21)

SEARCH = {
    "errorcode": 0,
    "data": {
        "oppHits": [
            {"id": "1001", "number": "EX-27-01", "title": "Main Street Digital Tools &ndash; FY27",
             "agency": "Example Development Administration", "agencyCode": "EX-EDA",
             "openDate": "11/18/2026", "closeDate": "02/01/2027", "oppStatus": "posted"},
            {"id": "1002", "number": "EX-27-02", "title": "Rural Data Hubs",
             "agency": "Example Rural Service", "agencyCode": "EX-RS",
             "openDate": "11/15/2026", "closeDate": "", "oppStatus": "forecasted"},
            {"id": "1003", "number": "EX-26-99", "title": "Old program",
             "agency": "Example Agency", "agencyCode": "EX",
             "openDate": "08/01/2026", "closeDate": "01/01/2027", "oppStatus": "posted"},
        ]
    },
}  # fmt: skip
DETAIL = {
    "data": {
        "synopsis": {
            "synopsisDesc": "<p>Grants for small firms that build <b>web and data tools</b>.</p>",
            "awardFloor": "25000",
            "awardCeiling": "150000",
            "applicantEligibilityDesc": "Small businesses and nonprofits.",
            "fundingDescLinkUrl": "https://eda.example.gov/main-street",
        }
    }
}


def test_search_payload_maps_readable_names_to_codes() -> None:
    source = GrantsGovSource(
        type="grantsgov",
        keyword="software",
        categories=["business_and_commerce", "community development"],
        eligibility=["small_business", "nonprofit"],
        include_forecasts=False,
        limit=10,
    )
    assert search_payload(source) == {
        "rows": 10,
        "sortBy": "openDate|desc",
        "oppStatuses": "posted",
        "keyword": "software",
        "fundingCategories": "BC|CD",
        "eligibilities": "23|12|13",
    }


def test_unknown_category_gets_a_suggestion(tmp_path: Any) -> None:
    path = tmp_path / "c.yaml"
    path.write_text("sources:\n  - type: grantsgov\n    categories: [buisness_and_commerce]\n")
    with pytest.raises(ConfigError, match="Did you mean 'business_and_commerce'"):
        load_config(path)


async def test_collects_open_opportunities_with_details() -> None:
    requests: list[tuple[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("robots.txt"):
            return httpx.Response(404)
        body = json.loads(request.content)
        requests.append((url.rsplit("/", 1)[-1], body))
        return httpx.Response(200, json=DETAIL if "fetchOpportunity" in url else SEARCH)

    source = GrantsGovSource(type="grantsgov", name="Grants", categories=["business_and_commerce"])
    settings = HttpSettings(min_delay_seconds=0)
    async with PoliteClient(settings, transport=httpx.MockTransport(handler)) as client:
        result = await collect_from(source, client, CUTOFF)

    assert result.errors == []
    assert result.too_old == 1
    first, second = result.leads
    assert first.url == "https://www.grants.gov/search-results-detail/1001"
    assert first.title == "Main Street Digital Tools \u2013 FY27"
    assert "Award range: $25,000 to $150,000" in first.text
    assert "web and data tools" in first.text and "<b>" not in first.text
    assert first.extra_urls == ["https://eda.example.gov/main-street"]
    assert "forecast (not yet open)" in second.text
    # One search, then details only for the two opportunities inside the lookback.
    assert [name for name, _ in requests] == ["search2", "fetchOpportunity", "fetchOpportunity"]
    assert requests[1][1] == {"opportunityId": 1001}


async def test_api_error_is_reported() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith("robots.txt"):
            return httpx.Response(404)
        return httpx.Response(200, json={"errorcode": 7, "msg": "bad request"})

    source = GrantsGovSource(type="grantsgov", details=False)
    settings = HttpSettings(min_delay_seconds=0)
    async with PoliteClient(settings, transport=httpx.MockTransport(handler)) as client:
        result = await collect_from(source, client, CUTOFF)
    assert result.errors == ["Grants.gov: API search failed: bad request"]
