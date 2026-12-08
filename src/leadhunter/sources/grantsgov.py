"""Federal funding opportunities from the public Grants.gov API.

Grants.gov's own RSS feeds now serve an HTML page, so this reads the
documented search API instead (``search2``, no key needed). Search results
carry only a title and dates, so by default each opportunity's synopsis,
award range and eligibility are fetched too (``fetchOpportunity``), one
request each, spaced like every other request to the host.
"""

from __future__ import annotations

import html
from datetime import UTC, datetime
from typing import Any

from leadhunter.config import GRANT_CATEGORIES, GRANT_ELIGIBILITY, GrantsGovSource
from leadhunter.duedates import is_sentinel, set_due
from leadhunter.http import PoliteClient
from leadhunter.models import RawLead
from leadhunter.scrub import scrub_contacts
from leadhunter.text import html_to_text

SEARCH_URL = "https://api.grants.gov/v1/api/search2"
DETAIL_API_URL = "https://api.grants.gov/v1/api/fetchOpportunity"
POSTING_URL = "https://www.grants.gov/search-results-detail/{id}"


def search_payload(source: GrantsGovSource) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "rows": source.limit,
        "sortBy": "openDate|desc",
        "oppStatuses": "forecasted|posted" if source.include_forecasts else "posted",
    }
    if source.keyword:
        payload["keyword"] = source.keyword
    if source.categories:
        payload["fundingCategories"] = "|".join(GRANT_CATEGORIES[c] for c in source.categories)
    if source.eligibility:
        payload["eligibilities"] = "|".join(GRANT_ELIGIBILITY[e] for e in source.eligibility)
    if source.agencies:
        payload["agencies"] = "|".join(source.agencies)
    return payload


async def collect(
    source: GrantsGovSource,
    client: PoliteClient,
    cutoff: datetime,
    *,
    stats: dict[str, int] | None = None,
) -> list[RawLead]:
    response = await client.post_json(SEARCH_URL, search_payload(source))
    response.raise_for_status()
    body = response.json()
    if body.get("errorcode") not in (0, None):
        raise ValueError(f"API search failed: {body.get('msg') or body.get('errorcode')}")
    hits = (body.get("data") or {}).get("oppHits") or []
    details: dict[str, dict[str, Any]] = {}
    if source.details:
        for hit in hits:
            opened = parse_us_date(hit.get("openDate"))
            if opened is not None and opened < cutoff:
                continue  # don't spend a request on something the lookback drops
            reply = await client.post_json(DETAIL_API_URL, {"opportunityId": int(hit["id"])})
            if reply.status_code == 200:
                details[str(hit["id"])] = (reply.json() or {}).get("data") or {}
    return parse_hits(hits, source.display_name, cutoff, details=details, stats=stats)


def parse_hits(
    hits: list[dict[str, Any]],
    source_name: str,
    cutoff: datetime,
    *,
    details: dict[str, dict[str, Any]] | None = None,
    stats: dict[str, int] | None = None,
) -> list[RawLead]:
    leads: list[RawLead] = []
    for hit in hits:
        opened = parse_us_date(hit.get("openDate"))
        if opened is not None and opened < cutoff:
            if stats is not None:
                stats["too_old"] = stats.get("too_old", 0) + 1
            continue
        opp_id = str(hit["id"])
        title = html.unescape(str(hit.get("title", ""))).strip()
        detail = (details or {}).get(opp_id) or {}
        synopsis = detail.get("synopsis") or {}
        forecast = hit.get("oppStatus") == "forecasted"
        status = "forecast (not yet open)" if forecast else "open"
        closes = parse_us_date(hit.get("closeDate"))
        if closes is not None and is_sentinel(closes.date()):
            # Grants.gov fills 01/01/2099 for programs with no fixed close date.
            due_line = "open-ended (no fixed close date; rolling or annual program)"
        else:
            due_line = hit.get("closeDate") or "not stated"
        lines = [
            title,
            f"Agency: {html.unescape(str(hit.get('agency') or hit.get('agencyCode') or ''))}",
            f"Opportunity number: {hit.get('number', '')}",
            f"Status: {status}",
            f"Posted: {hit.get('openDate') or 'unknown'}",
            f"Applications due: {due_line}",
        ]
        floor, ceiling = synopsis.get("awardFloor"), synopsis.get("awardCeiling")
        low, high = _amount(floor), _amount(ceiling)
        if low and high:
            lines.append(f"Award range: ${low} to ${high}")
        elif high:
            # Grants.gov fills a missing floor with 0 or 1; "$1 to $7,000,000" misleads.
            lines.append(f"Award: up to ${high}")
        elif low:
            lines.append(f"Award: from ${low}")
        if synopsis.get("estimatedFundingFormatted"):
            lines.append(f"Total program funding: ${synopsis['estimatedFundingFormatted']}")
        if synopsis.get("applicantEligibilityDesc"):
            eligibility = html_to_text(str(synopsis["applicantEligibilityDesc"]))
            lines.append(f"Eligibility: {scrub_contacts(eligibility)}")
        if synopsis.get("synopsisDesc"):
            lines.append("")
            lines.append(scrub_contacts(html_to_text(str(synopsis["synopsisDesc"]))))
        extra = [str(synopsis["fundingDescLinkUrl"])] if synopsis.get("fundingDescLinkUrl") else []
        lead = RawLead(
            source=source_name,
            source_type="grantsgov",
            url=POSTING_URL.format(id=opp_id),
            title=title or None,
            text="\n".join(lines),
            author=str(hit.get("agencyCode") or "") or None,
            published_at=opened,
            extra_urls=extra,
            forecast=forecast,
            solicitation_id=str(hit.get("number") or "") or None,
        )
        set_due(lead, closes.date() if closes else None)
        leads.append(lead)
    return leads


def parse_us_date(value: Any) -> datetime | None:
    """Grants.gov search dates look like 12/08/2026."""
    if not value:
        return None
    try:
        return datetime.strptime(str(value), "%m/%d/%Y").replace(tzinfo=UTC)
    except ValueError:
        return None


def _amount(value: Any) -> str | None:
    text = str(value or "").strip().replace(",", "")
    if not text or text.lower() == "none":
        return None
    try:
        number = float(text)
    except ValueError:
        return None
    return f"{number:,.0f}" if number > 1 else None  # 0 and 1 are placeholders
