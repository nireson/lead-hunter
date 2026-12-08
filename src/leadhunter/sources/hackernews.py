"""Hacker News comments via the public Algolia search API.

Good for the monthly "Who is hiring?" and "Freelancer? Seeking freelancer?"
threads: set ``story_id`` to the thread's item id.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from leadhunter.config import HackerNewsSource
from leadhunter.http import PoliteClient
from leadhunter.models import RawLead
from leadhunter.text import html_links, html_to_text

API_URL = "https://hn.algolia.com/api/v1/search_by_date"
ITEM_URL = "https://news.ycombinator.com/item?id={id}"


async def collect(
    source: HackerNewsSource, client: PoliteClient, cutoff: datetime
) -> list[RawLead]:
    tags = "comment" + (f",story_{source.story_id}" if source.story_id else "")
    params: dict[str, Any] = {
        "tags": tags,
        "hitsPerPage": source.limit,
        "numericFilters": f"created_at_i>{int(cutoff.timestamp())}",
    }
    if source.query:
        params["query"] = source.query
    response = await client.get(API_URL, params=params)
    response.raise_for_status()
    return parse_hits(response.json(), source.display_name, cutoff)


def parse_hits(payload: dict[str, Any], source_name: str, cutoff: datetime) -> list[RawLead]:
    leads: list[RawLead] = []
    for hit in payload.get("hits", []):
        created = datetime.fromtimestamp(int(hit["created_at_i"]), tz=UTC)
        if created < cutoff:
            continue
        html = str(hit.get("comment_text") or hit.get("story_text") or "")
        text = html_to_text(html)
        if not text:
            continue
        leads.append(
            RawLead(
                source=source_name,
                source_type="hackernews",
                url=ITEM_URL.format(id=hit["objectID"]),
                title=hit.get("story_title"),
                text=text,
                author=hit.get("author"),
                published_at=created,
                extra_urls=html_links(html),
            )
        )
    return leads
