"""Lead sources. Each one turns a config entry into a list of RawLeads.

Only feeds and documented public APIs are used. There is deliberately no
generic HTML scraper: job boards change markup constantly, and many forbid
scraping in their terms. If a site offers RSS, point an ``rss`` source at it.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime

from leadhunter.config import (
    HackerNewsSource,
    MastodonSource,
    RSSSource,
    SourceConfig,
    SubstackSource,
)
from leadhunter.http import PoliteClient
from leadhunter.models import RawLead, SourceResult
from leadhunter.sources import hackernews, mastodon, rss

logger = logging.getLogger(__name__)


async def collect_from(
    source: SourceConfig, client: PoliteClient, cutoff: datetime
) -> SourceResult:
    """Run one source, never raising: failures become entries in ``errors``."""
    name = source.display_name
    started = time.monotonic()
    result = SourceResult(source=name)
    try:
        leads: list[RawLead]
        if isinstance(source, RSSSource | SubstackSource):
            leads = await rss.collect(name, source.url, client, cutoff)
        elif isinstance(source, MastodonSource):
            leads = await mastodon.collect(source, client, cutoff)
        elif isinstance(source, HackerNewsSource):
            leads = await hackernews.collect(source, client, cutoff)
        else:  # pragma: no cover - the config union makes this unreachable
            raise TypeError(f"Unknown source type: {type(source).__name__}")
        result.leads = leads
    except Exception as exc:  # one bad source must not sink the run
        logger.warning("Source %s failed: %s", name, exc)
        result.errors.append(f"{name}: {exc}")
    result.seconds = time.monotonic() - started
    logger.info("%s: %d leads in %.1fs", name, len(result.leads), result.seconds)
    return result
