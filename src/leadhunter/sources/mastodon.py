"""Mastodon public hashtag timelines (documented, unauthenticated API)."""

from __future__ import annotations

import re
from datetime import datetime

from leadhunter.config import MastodonSource
from leadhunter.http import PoliteClient
from leadhunter.models import RawLead
from leadhunter.text import clean_title, html_links, html_to_text, truncate


async def collect(
    source: MastodonSource,
    client: PoliteClient,
    cutoff: datetime,
    *,
    stats: dict[str, int] | None = None,
) -> list[RawLead]:
    url = f"https://{source.instance}/api/v1/timelines/tag/{source.hashtag}"
    response = await client.get(url, params={"limit": source.limit})
    response.raise_for_status()
    return parse_statuses(response.json(), source.display_name, cutoff, stats=stats)


def parse_statuses(
    statuses: list[dict],
    source_name: str,
    cutoff: datetime,
    *,
    stats: dict[str, int] | None = None,
) -> list[RawLead]:
    leads: list[RawLead] = []
    for status in statuses:
        if status.get("reblog"):
            status = status["reblog"]
        created = datetime.fromisoformat(str(status["created_at"]).replace("Z", "+00:00"))
        if created < cutoff:
            if stats is not None:
                stats["too_old"] = stats.get("too_old", 0) + 1
            continue
        html = str(status.get("content", ""))
        # Mastodon wraps each hashtag in its own element, which leaves '#\ngolang'.
        text = re.sub(r"#\s+(?=\w)", "#", html_to_text(html))
        url = status.get("url") or status.get("uri")
        if not text or not url:
            continue
        account = status.get("account") or {}
        card = status.get("card") or {}
        extra = html_links(html)
        if card.get("url"):
            extra.append(str(card["url"]))
        leads.append(
            RawLead(
                source=source_name,
                source_type="mastodon",
                url=str(url),
                text=text,
                title=truncate(clean_title(text.split("\n", 1)[0]), 100) or None,
                author=account.get("acct"),
                published_at=created,
                extra_urls=[u for u in dict.fromkeys(extra) if u != url],
            )
        )
    return leads
