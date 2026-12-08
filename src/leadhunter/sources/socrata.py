"""City bid lists published as open data on Socrata portals (no key needed).

* NYC City Record Online (data.cityofnewyork.us, dataset dg92-zbpx): every
  notice the City Record prints, including solicitations from all city
  agencies, with a due date, PIN and description. Public domain.
* LA RAMP open bids (data.lacity.org, dataset hf3r-utnq): open bids from the
  City of Los Angeles, LA County, LADWP, LAUSD and the ports, with a close
  date. CC0. Listings are title-only; the posting pages are a JavaScript app,
  so the model judges these from title, category and type.

Both are read through the documented SODA JSON API. Contact columns (names,
phone numbers, emails) are never requested, and contact details inside
descriptions are scrubbed before anything else sees them. Anonymous access is
rate-limited, which one request per run stays far under.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from leadhunter.config import LARampSource, NYCCityRecordSource
from leadhunter.duedates import parse_iso, set_due
from leadhunter.http import PoliteClient
from leadhunter.models import RawLead
from leadhunter.scrub import scrub_contacts
from leadhunter.text import html_to_text

NYC_URL = "https://data.cityofnewyork.us/resource/dg92-zbpx.json"
NYC_POSTING_URL = "https://a856-cityrecord.nyc.gov/RequestDetail/{id}"
NYC_ZONE = "America/New_York"
# No contact_name, contact_phone, email or address_to_request: they aren't needed.
NYC_FIELDS = (
    "request_id,start_date,end_date,agency_name,type_of_notice_description,"
    "category_description,short_title,selection_method_description,section_name,pin,"
    "due_date,additional_description_1"
)
LA_URL = "https://data.lacity.org/resource/hf3r-utnq.json"
LA_ZONE = "America/Los_Angeles"
DESCRIPTION_CHARS = 4000


def nyc_params(source: NYCCityRecordSource, cutoff: datetime) -> dict[str, str]:
    since = cutoff.astimezone(ZoneInfo(NYC_ZONE)).strftime("%Y-%m-%dT00:00:00")
    return {
        "$select": NYC_FIELDS,
        "$where": f"type_of_notice_description='Solicitation' AND start_date >= '{since}'",
        "$order": "start_date DESC",
        "$limit": str(source.limit),
    }


async def collect_nyc(
    source: NYCCityRecordSource,
    client: PoliteClient,
    cutoff: datetime,
    *,
    stats: dict[str, int] | None = None,
) -> list[RawLead]:
    response = await client.get(NYC_URL, params=nyc_params(source, cutoff))
    response.raise_for_status()
    rows = response.json()
    if not isinstance(rows, list):
        raise ValueError(f"unexpected reply from {NYC_URL}: {str(rows)[:120]}")
    return parse_nyc(rows, source, cutoff, stats=stats)


def _fix_quotes(text: str) -> str:
    """City Record text has \x1a (SUB) where a curly apostrophe or quote was."""
    return text.replace("\x1a", "'")


def _wanted(value: str, choices: list[str]) -> bool:
    if not choices:
        return True
    low = value.lower()
    return any(choice.lower() in low for choice in choices)


def parse_nyc(
    rows: list[dict[str, Any]],
    source: NYCCityRecordSource,
    cutoff: datetime,
    *,
    stats: dict[str, int] | None = None,
) -> list[RawLead]:
    stats = stats if stats is not None else {}
    leads: list[RawLead] = []
    for row in rows:
        if (row.get("type_of_notice_description") or "Solicitation") != "Solicitation":
            continue
        category = str(row.get("category_description") or "")
        agency = str(row.get("agency_name") or "")
        if source.categories and category not in source.categories:
            continue
        if not _wanted(agency, source.agencies):
            continue
        posted = parse_iso(row.get("start_date"), NYC_ZONE)
        if posted is not None and posted < cutoff:
            stats["too_old"] = stats.get("too_old", 0) + 1
            continue
        title = _fix_quotes(" ".join(str(row.get("short_title") or "").split()))
        due = parse_iso(row.get("due_date"), NYC_ZONE)
        pin = str(row.get("pin") or "").strip()
        lines = [
            title,
            f"Agency: {agency or 'not stated'} (City of New York)",
            f"Category: {category or 'not stated'}",
            f"Selection method: {row.get('selection_method_description') or 'not stated'}",
            f"PIN: {pin or 'not stated'}",
            f"Posted: {posted.date().isoformat() if posted else 'unknown'}",
            f"Responses due: {due.strftime('%Y-%m-%d %H:%M') + ' ET' if due else 'not stated'}",
        ]
        body = _fix_quotes(html_to_text(str(row.get("additional_description_1") or "")))
        if body:
            lines += ["", scrub_contacts(body)[:DESCRIPTION_CHARS]]
        lead = RawLead(
            source=source.display_name,
            source_type="nyc_city_record",
            url=NYC_POSTING_URL.format(id=row.get("request_id", "")),
            title=title or None,
            text="\n".join(lines),
            author=agency or None,
            published_at=posted,
            solicitation_id=pin or None,
        )
        set_due(lead, due, local_zone=NYC_ZONE)
        leads.append(lead)
    if len(leads) > source.limit:
        stats["over_limit"] = stats.get("over_limit", 0) + len(leads) - source.limit
        leads = leads[: source.limit]
    return leads


def la_params(source: LARampSource) -> dict[str, str]:
    return {"$order": "bidpost DESC", "$limit": str(source.limit)}


async def collect_la(
    source: LARampSource,
    client: PoliteClient,
    cutoff: datetime,
    *,
    stats: dict[str, int] | None = None,
) -> list[RawLead]:
    response = await client.get(LA_URL, params=la_params(source))
    response.raise_for_status()
    rows = response.json()
    if not isinstance(rows, list):
        raise ValueError(f"unexpected reply from {LA_URL}: {str(rows)[:120]}")
    return parse_la(rows, source, cutoff, stats=stats)


def parse_la(
    rows: list[dict[str, Any]],
    source: LARampSource,
    cutoff: datetime,
    *,
    stats: dict[str, int] | None = None,
) -> list[RawLead]:
    stats = stats if stats is not None else {}
    leads: list[RawLead] = []
    for row in rows:
        category = str(row.get("category") or "")
        department = str(row.get("department") or "")
        if source.categories and category.lower() not in {c.lower() for c in source.categories}:
            continue
        if not _wanted(department, source.departments):
            continue
        # RAMP timestamps are UTC with no offset; shown and compared in LA time.
        posted = parse_iso(row.get("bidpost"))
        if source.apply_lookback and posted is not None and posted < cutoff:
            stats["too_old"] = stats.get("too_old", 0) + 1
            continue
        title = " ".join(str(row.get("title") or "").split())
        due = parse_iso(row.get("closedate"))
        link = row.get("url")
        url = link.get("url") if isinstance(link, dict) else link
        bid_type = str(row.get("type") or "")
        lines = [
            title,
            f"Agency: {department or 'not stated'} (Los Angeles area, via LA RAMP)",
            f"Category: {category or 'not stated'}",
            f"Bid type: {bid_type if bid_type and bid_type != 'None' else 'not stated'}",
            f"Status: {row.get('stagename') or 'not stated'}",
            f"Posted: {_la_day(posted)}",
        ]
        if due is not None:
            local = due.astimezone(ZoneInfo(LA_ZONE))
            lines.append(f"Responses due: {local.strftime('%Y-%m-%d %H:%M')} PT")
        else:
            lines.append("Responses due: not stated")
        lines.append("(RAMP lists only the title; details are on the posting page.)")
        rampid = str(row.get("rampid") or "").strip()
        lead = RawLead(
            source=source.display_name,
            source_type="la_ramp",
            url=str(url or "https://www.rampla.org/s/"),
            title=title or None,
            text="\n".join(lines),
            author=department or None,
            published_at=posted,
            solicitation_id=rampid or None,
            open_listing=not source.apply_lookback,
        )
        set_due(lead, due, local_zone=LA_ZONE)
        leads.append(lead)
    leads.sort(key=lambda lead: lead.published_at or cutoff, reverse=True)
    if len(leads) > source.limit:
        stats["over_limit"] = stats.get("over_limit", 0) + len(leads) - source.limit
        leads = leads[: source.limit]
    return leads


def _la_day(when: datetime | None) -> str:
    return when.astimezone(ZoneInfo(LA_ZONE)).date().isoformat() if when else "unknown"
