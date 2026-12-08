"""RSS and Atom feeds (job boards, association career centers, Substack, etc.)."""

from __future__ import annotations

import calendar
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urljoin

import feedparser

from leadhunter.http import PoliteClient
from leadhunter.models import RawLead
from leadhunter.text import html_links, html_to_text, truncate


async def collect(
    name: str,
    url: str,
    client: PoliteClient,
    cutoff: datetime,
    *,
    limit: int | None = None,
    roundup: bool = False,
    stats: dict[str, int] | None = None,
    warnings: list[str] | None = None,
) -> list[RawLead]:
    response = await client.get(url)
    response.raise_for_status()
    content_type = response.headers.get("content-type", "")
    head = response.text[:2000].lstrip().lower()
    looks_html = head.startswith(("<!doctype html", "<html")) or (
        "html" in content_type and "<rss" not in head
    )
    if looks_html:
        raise ValueError(f"{url} returned an HTML page, not an RSS/Atom feed")
    leads = parse_feed(
        response.text,
        name,
        cutoff,
        stats=stats,
        roundup=roundup,
        base_url=str(response.url),
        warnings=warnings,
    )
    leads.sort(key=lambda lead: lead.published_at or cutoff, reverse=True)
    for lead in leads:
        lead.roundup = roundup
    if limit and len(leads) > limit:
        # Reported next to the source, like items older than the lookback.
        if stats is not None:
            stats["over_limit"] = stats.get("over_limit", 0) + len(leads) - limit
        return leads[:limit]
    return leads


def parse_feed(
    body: str,
    source_name: str,
    cutoff: datetime,
    *,
    stats: dict[str, int] | None = None,
    roundup: bool = False,
    base_url: str | None = None,
    warnings: list[str] | None = None,
    now: datetime | None = None,
) -> list[RawLead]:
    """Turn feed XML into RawLeads.

    Relative item links are resolved against ``base_url``. Dates more than two
    days in the future are treated as unknown. Problems that don't stop the
    feed from being read (malformed XML, items without a link) are appended to
    ``warnings`` so they show up in the run's Problems list.
    """
    feed = feedparser.parse(body)
    if feed.bozo and not feed.entries:
        raise ValueError(f"could not parse feed: {feed.bozo_exception}")
    if feed.bozo and warnings is not None:
        warnings.append(
            f"{source_name}: feed is malformed ({feed.bozo_exception}); "
            f"read {_items(len(feed.entries))}, some may be missing"
        )
    latest = (now or datetime.now(UTC)) + timedelta(days=2)
    counts: dict[str, int] = {}

    def count(key: str) -> None:
        counts[key] = counts.get(key, 0) + 1
        if stats is not None:
            stats[key] = stats.get(key, 0) + 1

    leads: list[RawLead] = []
    for entry in feed.entries:
        published = entry_datetime(entry)
        if published is None:
            count("undated")
        if published is not None and published > latest:
            count("future_dated")
            published = None
        if published is not None and published < cutoff:
            count("too_old")
            continue

        title = str(entry.get("title", "")).strip()
        content = entry.get("content") or []
        body_html = content[0].get("value", "") if content else entry.get("summary", "")
        body_text = html_to_text(str(body_html), keep_links=roundup)
        text = f"{title}\n\n{body_text}".strip()
        if not title and body_text:
            # Untitled items still have a description; its first line stands in.
            title = truncate(body_text.split("\n", 1)[0], 100)
            count("untitled")
        link = str(entry.get("link", "")).strip()
        if link and base_url:
            link = urljoin(base_url, link)
        if not text:
            count("empty")
            continue
        if not link:
            count("no_link")
            continue

        leads.append(
            RawLead(
                source=source_name,
                source_type="rss",
                url=link,
                title=title or None,
                text=text,
                author=entry.get("author"),
                published_at=published,
                extra_urls=[u for u in html_links(str(body_html)) if u != link],
            )
        )
    if warnings is not None:
        if counts.get("no_link"):
            warnings.append(f"{source_name}: skipped {_items(counts['no_link'])} with no link")
        if counts.get("empty"):
            warnings.append(
                f"{source_name}: skipped {_items(counts['empty'])} with no title and no text"
            )
        if counts.get("untitled"):
            warnings.append(
                f"{source_name}: {_items(counts['untitled'])} had no title; "
                "used the first line of the description"
            )
        if counts.get("future_dated"):
            warnings.append(
                f"{source_name}: {_items(counts['future_dated'])} dated in the future; "
                "their dates were ignored"
            )
    return leads


def entry_datetime(entry: Any) -> datetime | None:
    for field in ("published_parsed", "updated_parsed"):
        parsed = entry.get(field)
        if parsed:
            return datetime.fromtimestamp(calendar.timegm(parsed), tz=UTC)
    return None


def _items(n: int) -> str:
    return f"{n} item" if n == 1 else f"{n} items"
