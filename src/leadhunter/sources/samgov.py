"""Federal contract opportunities from SAM.gov's public CSV extract.

SAM.gov's search API needs a key, but GSA also publishes every notice as one
CSV file (the "Contract Opportunities" data extract, linked from
sam.gov/data-services and data.gov), refreshed daily and free to download.
Its terms forbid scraping the site, so this reads the extract instead:

* downloaded at most once per ``max_age_hours`` into ``cache_dir`` (about
  230 MB; the download takes a minute or so), or read from ``file``;
* streamed row by row, so memory stays small;
* filtered in code on NAICS code, place-of-performance state, notice type and
  posting date. Only matching rows become leads.

The extract keeps notices marked Active for weeks after their response date,
so each lead carries ``ResponseDeadLine`` as a structured due date and the
pipeline drops past-due notices before the model sees them. Contact columns
are never read, and contact details in the description are scrubbed.
"""

from __future__ import annotations

import csv
import html
import logging
import tempfile
import time
from collections.abc import Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from leadhunter.config import SAMGOV_NOTICE_TYPES, SamGovSource
from leadhunter.duedates import parse_iso, set_due
from leadhunter.http import PoliteClient
from leadhunter.models import RawLead
from leadhunter.scrub import scrub_contacts
from leadhunter.text import html_to_text

logger = logging.getLogger(__name__)

POSTING_URL = "https://sam.gov/opp/{id}/view"
# The extract is Windows-1252 text; a few rows carry bytes outside it.
ENCODING = "cp1252"
DESCRIPTION_CHARS = 6000
CLOSED_TYPES = ("Award Notice", "Sale of Surplus Property", "Intent to Bundle")


async def collect(
    source: SamGovSource,
    client: PoliteClient,
    cutoff: datetime,
    *,
    stats: dict[str, int] | None = None,
) -> list[RawLead]:
    if source.file:
        return parse_file(Path(source.file).expanduser(), source, cutoff, stats=stats)
    if not client.caching:
        # Offline replay: the "download" is a snapshot served from disk. Don't let it
        # land in the cache, where a later live run would mistake it for today's file.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "extract.csv"
            await client.download(source.url, path)
            return parse_file(path, source, cutoff, stats=stats)
    path = Path(source.cache_dir).expanduser() / "samgov-contract-opportunities.csv"
    if not _fresh(path, source.max_age_hours):
        logger.info("Downloading the SAM.gov extract to %s", path)
        size = await client.download(source.url, path)
        logger.info("SAM.gov extract: %.0f MB", size / 1e6)
    return parse_file(path, source, cutoff, stats=stats)


def _fresh(path: Path, max_age_hours: float) -> bool:
    try:
        age = time.time() - path.stat().st_mtime
    except OSError:
        return False
    return age < max_age_hours * 3600


def read_rows(path: Path) -> Iterator[dict[str, str]]:
    csv.field_size_limit(1 << 30)
    with path.open(newline="", encoding=ENCODING, errors="replace") as fh:
        yield from csv.DictReader(fh)


def parse_file(
    path: Path,
    source: SamGovSource,
    cutoff: datetime,
    *,
    stats: dict[str, int] | None = None,
) -> list[RawLead]:
    return parse_rows(read_rows(path), source, cutoff, stats=stats)


def matches(row: dict[str, str], source: SamGovSource) -> bool:
    """Does this extract row fit the source's NAICS, state and notice-type filters?"""
    if (row.get("Active") or "").strip().lower() != "yes":
        return False
    # Type is the notice's current form; BaseType is what it started as. An amended
    # solicitation can show up as a Special Notice, so BaseType decides, but a notice
    # that is now an award or a sole-source justification is no longer open to bids.
    current = (row.get("Type") or "").strip()
    if current.startswith(CLOSED_TYPES) or "Justification" in current:
        return False
    wanted = {SAMGOV_NOTICE_TYPES[t] for t in source.notice_types}
    if ((row.get("BaseType") or "").strip() or current) not in wanted:
        return False
    naics = (row.get("NaicsCode") or "").strip()
    if source.naics and not any(naics.startswith(code) for code in source.naics):
        return False
    state = (row.get("PopState") or "").strip().upper()
    if source.states and not (state in source.states or (not state and source.include_no_state)):
        return False
    return not (source.set_aside_only and not (row.get("SetASide") or "").strip())


def parse_rows(
    rows: Iterable[dict[str, str]],
    source: SamGovSource,
    cutoff: datetime,
    *,
    stats: dict[str, int] | None = None,
) -> list[RawLead]:
    stats = stats if stats is not None else {}
    leads: list[RawLead] = []
    for row in rows:
        if not matches(row, source):
            continue
        posted = posted_at(row)
        if posted is not None and posted < cutoff:
            stats["too_old"] = stats.get("too_old", 0) + 1
            continue
        leads.append(to_lead(row, source.display_name, posted))
    leads.sort(key=lambda lead: lead.published_at or cutoff, reverse=True)
    if len(leads) > source.limit:
        stats["over_limit"] = stats.get("over_limit", 0) + len(leads) - source.limit
        leads = leads[: source.limit]
    return leads


def posted_at(row: dict[str, Any]) -> datetime | None:
    """PostedDate looks like '2026-12-07 18:16:57' (UTC)."""
    text = str(row.get("PostedDate") or "").strip()
    if not text:
        return None
    try:
        return datetime.fromisoformat(text[:19]).replace(tzinfo=UTC)
    except ValueError:
        return None


def to_lead(row: dict[str, str], source_name: str, posted: datetime | None) -> RawLead:
    title = html.unescape((row.get("Title") or "").strip())
    agency = " / ".join(
        part.strip()
        for part in (row.get("Department/Ind.Agency"), row.get("Sub-Tier"), row.get("Office"))
        if part and part.strip()
    )
    due_text = (row.get("ResponseDeadLine") or "").strip()
    due = parse_iso(due_text)
    place = ", ".join(
        p.strip() for p in (row.get("PopCity"), row.get("PopState")) if p and p.strip()
    )
    sol = (row.get("Sol#") or "").strip()
    lines = [
        title,
        f"Agency: {agency or 'not stated'}",
        f"Notice type: {(row.get('Type') or '').strip() or 'not stated'}",
        f"Solicitation number: {sol or 'not stated'}",
        f"Posted: {posted.date().isoformat() if posted else 'unknown'}",
        f"Responses due: {due.strftime('%Y-%m-%d %H:%M %Z').strip() if due else 'not stated'}",
    ]
    if (row.get("SetASide") or "").strip():
        lines.append(f"Set-aside: {row['SetASide'].strip()}")
    if (row.get("NaicsCode") or "").strip():
        lines.append(f"NAICS code: {row['NaicsCode'].strip()}")
    if place:
        lines.append(f"Place of performance: {place}")
    description = (row.get("Description") or "").strip()
    if description and description != title:
        if "<" in description:
            description = html_to_text(description)
        lines += ["", scrub_contacts(description)[:DESCRIPTION_CHARS]]
    notice_id = (row.get("NoticeId") or "").strip()
    lead = RawLead(
        source=source_name,
        source_type="samgov",
        url=POSTING_URL.format(id=notice_id) if notice_id else (row.get("Link") or ""),
        title=title or None,
        text="\n".join(lines),
        author=(row.get("Department/Ind.Agency") or "").strip() or None,
        published_at=posted,
        solicitation_id=sol or notice_id or None,
    )
    set_due(lead, due)
    return lead
