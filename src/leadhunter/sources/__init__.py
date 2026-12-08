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
    LARampSource,
    MastodonSource,
    NYCCityRecordSource,
    RSSSource,
    SamGovSource,
    SourceConfig,
    SubstackSource,
)
from leadhunter.filters import keyword_pattern
from leadhunter.http import HostUnreachable, PoliteClient, RobotsDisallowed
from leadhunter.models import RawLead, Rejection, SourceResult
from leadhunter.sources import grantsgov, hackernews, mastodon, rss, samgov, socrata
from leadhunter.text import clean_title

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
        elif isinstance(source, SamGovSource):
            leads = await samgov.collect(source, client, cutoff, stats=stats)
        elif isinstance(source, NYCCityRecordSource):
            leads = await socrata.collect_nyc(source, client, cutoff, stats=stats)
        elif isinstance(source, LARampSource):
            leads = await socrata.collect_la(source, client, cutoff, stats=stats)
        else:  # pragma: no cover - the config union makes this unreachable
            raise TypeError(f"Unknown source type: {type(source).__name__}")
        result.leads, result.rejected = apply_source_keywords(leads, source.keywords)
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


def apply_source_keywords(
    leads: list[RawLead], keywords: list[str]
) -> tuple[list[RawLead], list[Rejection]]:
    """Keep items that mention one of the source's own keywords; list the rest."""
    pattern = keyword_pattern(keywords)
    if pattern is None:
        return leads, []
    kept: list[RawLead] = []
    dropped: list[Rejection] = []
    for lead in leads:
        if pattern.search(f"{lead.title or ''}\n{lead.text}"):
            kept.append(lead)
        else:
            dropped.append(
                Rejection(
                    stage="keywords",
                    reason="none of this source's keywords appear",
                    title=clean_title(lead.title or lead.text.split("\n", 1)[0][:80]),
                    organization=lead.author or "",
                    source=lead.source,
                    url=lead.url,
                )
            )
    return kept, dropped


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
