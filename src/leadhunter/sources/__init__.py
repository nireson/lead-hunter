"""Lead sources. Each one turns a config entry into a list of RawLeads.

Only feeds and documented public APIs are used. There is deliberately no
generic HTML scraper: job boards change markup constantly, and many forbid
scraping in their terms. If a site offers RSS, point an ``rss`` source at it.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime

import httpx

from leadhunter.config import (
    GrantsGovSource,
    HackerNewsSource,
    MastodonSource,
    RSSSource,
    SourceConfig,
    SubstackSource,
)
from leadhunter.http import HostUnreachable, PoliteClient, RobotsDisallowed
from leadhunter.models import RawLead, SourceResult
from leadhunter.sources import grantsgov, hackernews, mastodon, rss

logger = logging.getLogger(__name__)

EXPECTED_ERRORS = (RobotsDisallowed, HostUnreachable, httpx.HTTPError, ValueError)


async def collect_from(
    source: SourceConfig, client: PoliteClient, cutoff: datetime
) -> SourceResult:
    """Run one source, never raising: failures become entries in ``errors``."""
    name = source.display_name
    started = time.monotonic()
    result = SourceResult(source=name)
    stats: dict[str, int] = {}
    warnings: list[str] = []
    try:
        leads: list[RawLead]
        if isinstance(source, RSSSource | SubstackSource):
            leads = await rss.collect(
                name,
                source.url,
                client,
                cutoff,
                limit=source.limit,
                roundup=source.roundup,
                stats=stats,
                warnings=warnings,
            )
        elif isinstance(source, MastodonSource):
            leads = await mastodon.collect(source, client, cutoff, stats=stats)
        elif isinstance(source, HackerNewsSource):
            leads = await hackernews.collect(source, client, cutoff, stats=stats)
        elif isinstance(source, GrantsGovSource):
            leads = await grantsgov.collect(source, client, cutoff, stats=stats)
        else:  # pragma: no cover - the config union makes this unreachable
            raise TypeError(f"Unknown source type: {type(source).__name__}")
        result.leads = leads
    except Exception as exc:  # one bad source must not sink the run
        result.errors.append(f"{name}: {describe_error(exc)}")
        # Expected failures are already explained in one line; keep tracebacks for bugs.
        expected = isinstance(exc, EXPECTED_ERRORS)
        logger.debug("Source %s failed: %s", name, describe_error(exc), exc_info=not expected)
    result.warnings = warnings
    result.too_old = stats.get("too_old", 0)
    result.over_limit = stats.get("over_limit", 0)
    result.undated = stats.get("undated", 0)
    result.seconds = time.monotonic() - started
    noun = "item" if len(result.leads) == 1 else "items"
    logger.info("%s: %d %s in %.1fs", name, len(result.leads), noun, result.seconds)
    return result


def describe_error(exc: Exception) -> str:
    """A one-line explanation of why a source failed."""
    if isinstance(exc, RobotsDisallowed | HostUnreachable):
        return str(exc)
    if isinstance(exc, httpx.HTTPStatusError):
        return f"HTTP {exc.response.status_code} from {exc.request.url}"
    if isinstance(exc, httpx.TimeoutException):
        return f"timed out fetching {exc.request.url}"
    if isinstance(exc, httpx.HTTPError):
        return f"{type(exc).__name__}: {exc}"
    return str(exc) or type(exc).__name__
