"""Hacker News comments via the public Algolia search API.

Good for the monthly "Ask HN: Who is hiring?" thread: set ``thread:
who_is_hiring`` to find the current one automatically, or ``story_id`` to pin
a specific thread. Comments in "Who wants to be hired?" threads are people
looking for work, not leads, so they are skipped by default.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from leadhunter.config import HackerNewsSource
from leadhunter.http import PoliteClient
from leadhunter.models import RawLead
from leadhunter.text import html_links, html_to_text, truncate

API_URL = "https://hn.algolia.com/api/v1/search_by_date"
ITEM_URL = "https://news.ycombinator.com/item?id={id}"
JOB_SEEKER_TITLES = ("who wants to be hired", "seeking work")
THREAD_TITLES = {"who_is_hiring": "Ask HN: Who is hiring?"}


async def collect(
    source: HackerNewsSource,
    client: PoliteClient,
    cutoff: datetime,
    *,
    stats: dict[str, int] | None = None,
) -> list[RawLead]:
    story_id = source.story_id
    if story_id is None and source.thread:
        story_id = await find_thread(client, THREAD_TITLES[source.thread])
    tags = "comment" + (f",story_{story_id}" if story_id else "")
    params: dict[str, Any] = {
        "tags": tags,
        "hitsPerPage": source.limit,
        "numericFilters": f"created_at_i>{int(cutoff.timestamp())}",
    }
    if source.query:
        params["query"] = source.query
    response = await client.get(API_URL, params=params)
    response.raise_for_status()
    return parse_hits(
        response.json(),
        source.display_name,
        cutoff,
        skip_job_seekers=source.skip_job_seekers,
        stats=stats,
        top_level_of=story_id,
    )


async def find_thread(client: PoliteClient, title_prefix: str) -> int:
    """Return the id of the newest whoishiring story whose title starts with title_prefix."""
    response = await client.get(
        API_URL, params={"tags": "story,author_whoishiring", "hitsPerPage": 10}
    )
    response.raise_for_status()
    for hit in response.json().get("hits", []):
        if str(hit.get("title", "")).startswith(title_prefix):
            return int(hit["objectID"])
    raise ValueError(f"could not find a recent '{title_prefix}' thread")


def parse_hits(
    payload: dict[str, Any],
    source_name: str,
    cutoff: datetime | None,
    *,
    skip_job_seekers: bool = True,
    stats: dict[str, int] | None = None,
    top_level_of: int | None = None,
) -> list[RawLead]:
    """Turn Algolia hits into RawLeads.

    With ``top_level_of`` set to a thread's story id, replies inside the thread
    ("Do you hire outside the US?") are skipped: only top-level comments are job
    posts. Each lead's title is the comment's first line, which in hiring threads
    is "Company | Role | Location | ...".
    """
    leads: list[RawLead] = []
    for hit in payload.get("hits", []):
        if top_level_of is not None and hit.get("parent_id") not in (None, top_level_of):
            if stats is not None:
                stats["replies"] = stats.get("replies", 0) + 1
            continue
        created = datetime.fromtimestamp(int(hit["created_at_i"]), tz=UTC)
        if cutoff is not None and created < cutoff:
            if stats is not None:
                stats["too_old"] = stats.get("too_old", 0) + 1
            continue
        story_title = str(hit.get("story_title") or "")
        if skip_job_seekers and any(t in story_title.lower() for t in JOB_SEEKER_TITLES):
            if stats is not None:
                stats["job_seekers"] = stats.get("job_seekers", 0) + 1
            continue
        html = str(hit.get("comment_text") or hit.get("story_text") or "")
        text = html_to_text(html)
        if not text:
            continue
        first_line = text.strip().split("\n", 1)[0].strip()
        if len(first_line) < 20:  # "Acme (" followed by a link on the next line
            first_line = " ".join(text.split())
        leads.append(
            RawLead(
                source=source_name,
                source_type="hackernews",
                url=ITEM_URL.format(id=hit["objectID"]),
                title=truncate(first_line, 100) or story_title or None,
                text=text,
                author=hit.get("author"),
                published_at=created,
                extra_urls=html_links(html),
            )
        )
    return leads
