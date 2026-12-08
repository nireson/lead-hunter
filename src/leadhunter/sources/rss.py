"""RSS and Atom feeds (job boards, association career centers, Substack, etc.)."""

from __future__ import annotations

import calendar
from datetime import UTC, datetime
from typing import Any

import feedparser

from leadhunter.http import PoliteClient
from leadhunter.models import RawLead
from leadhunter.text import html_links, html_to_text


async def collect(
    name: str,
    url: str,
    client: PoliteClient,
    cutoff: datetime,
    *,
    limit: int | None = None,
    roundup: bool = False,
    stats: dict[str, int] | None = None,
) -> list[RawLead]:
    response = await client.get(url)
    response.raise_for_status()
    content_type = response.headers.get("content-type", "")
    if "html" in content_type and "<rss" not in response.text[:2000]:
        raise ValueError(f"{url} returned an HTML page, not an RSS/Atom feed")
    leads = parse_feed(response.text, name, cutoff, stats=stats, roundup=roundup)
    leads.sort(key=lambda lead: lead.published_at or cutoff, reverse=True)
    for lead in leads:
        lead.roundup = roundup
    return leads[:limit] if limit else leads


def parse_feed(
    body: str,
    source_name: str,
    cutoff: datetime,
    *,
    stats: dict[str, int] | None = None,
    roundup: bool = False,
) -> list[RawLead]:
    feed = feedparser.parse(body)
    if feed.bozo and not feed.entries:
        raise ValueError(f"could not parse feed: {feed.bozo_exception}")

    leads: list[RawLead] = []
    for entry in feed.entries:
        published = entry_datetime(entry)
        if published is not None and published < cutoff:
            if stats is not None:
                stats["too_old"] = stats.get("too_old", 0) + 1
            continue

        title = str(entry.get("title", "")).strip()
        content = entry.get("content") or []
        body_html = content[0].get("value", "") if content else entry.get("summary", "")
        body_text = html_to_text(str(body_html), keep_links=roundup)
        text = f"{title}\n\n{body_text}".strip()
        link = str(entry.get("link", "")).strip()
        if not text or not link:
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
    return leads


def entry_datetime(entry: Any) -> datetime | None:
    for field in ("published_parsed", "updated_parsed"):
        parsed = entry.get(field)
        if parsed:
            return datetime.fromtimestamp(calendar.timegm(parsed), tz=UTC)
    return None
