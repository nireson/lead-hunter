"""RSS and Atom feeds (job boards, association career centers, Substack, etc.)."""

from __future__ import annotations

import calendar
from datetime import UTC, datetime
from typing import Any

import feedparser

from leadhunter.http import PoliteClient
from leadhunter.models import RawLead
from leadhunter.text import html_links, html_to_text


async def collect(name: str, url: str, client: PoliteClient, cutoff: datetime) -> list[RawLead]:
    response = await client.get(url)
    response.raise_for_status()
    return parse_feed(response.text, name, cutoff)


def parse_feed(body: str, source_name: str, cutoff: datetime) -> list[RawLead]:
    feed = feedparser.parse(body)
    if feed.bozo and not feed.entries:
        raise ValueError(f"could not parse feed: {feed.bozo_exception}")

    leads: list[RawLead] = []
    for entry in feed.entries:
        published = entry_datetime(entry)
        if published is not None and published < cutoff:
            continue

        title = str(entry.get("title", "")).strip()
        content = entry.get("content") or []
        body_html = content[0].get("value", "") if content else entry.get("summary", "")
        body_text = html_to_text(str(body_html))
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
