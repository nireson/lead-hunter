"""Check that each lead's link still works and points at a specific posting."""

from __future__ import annotations

import asyncio
import logging
from urllib.parse import urlsplit

import httpx

from leadhunter.config import ValidationSettings
from leadhunter.filters import lead_rejection
from leadhunter.http import HostUnreachable, PoliteClient, RobotsDisallowed
from leadhunter.models import Lead, LinkStatus, Rejection

logger = logging.getLogger(__name__)

# Status codes that usually mean "we don't serve bots", not "this page is gone".
BLOCKED_STATUSES = {401, 403, 429}


async def validate_leads(
    leads: list[Lead],
    client: PoliteClient,
    settings: ValidationSettings,
    rejected: list[Rejection] | None = None,
) -> list[Lead]:
    """Return the leads worth keeping, each with ``link_status`` filled in.

    Dropped: dead links (404, 410 and other 4xx) and links that redirect to a
    generic careers page. Kept but flagged: links we were blocked from, that
    timed out or returned 5xx (the site may just be briefly down), or that
    robots.txt told us not to fetch.
    """
    results = await asyncio.gather(*(_check(lead, client, settings) for lead in leads))
    kept = [lead for lead, reason in results if reason is None]
    if rejected is not None:
        rejected.extend(
            lead_rejection(lead, "link check", reason) for lead, reason in results if reason
        )
    logger.info("Link check: kept %d of %d", len(kept), len(leads))
    return kept


async def _check(
    lead: Lead, client: PoliteClient, settings: ValidationSettings
) -> tuple[Lead, str | None]:
    """Return the lead and a reason to drop it, or None to keep it."""
    url = lead.best_url
    if not url.startswith(("http://", "https://")):
        return lead, f"not a full URL: {url[:60]!r}"
    try:
        response = await client.get_page(url)
    except RobotsDisallowed:
        lead.link_status = LinkStatus.ROBOTS
        return lead, None
    except (httpx.TimeoutException, HostUnreachable):
        lead.link_status = LinkStatus.UNVERIFIED
        return lead, None
    except (httpx.HTTPError, ValueError) as exc:
        logger.debug("Dropping %s: %s", url, exc)
        return lead, f"link failed: {type(exc).__name__}"

    if response.status_code in BLOCKED_STATUSES or response.status_code >= 500:
        lead.link_status = LinkStatus.UNVERIFIED
        return lead, None
    if response.status_code >= 400:
        logger.debug("Dropping %s: HTTP %s", url, response.status_code)
        return lead, f"dead link (HTTP {response.status_code})"
    if response.history and not urlsplit(str(response.url)).path.strip("/"):
        return lead, "link redirects to the site's home page; the posting is gone"
    if is_generic_page(str(response.url), settings.generic_paths):
        logger.debug("Dropping %s: lands on generic page %s", url, response.url)
        return lead, f"link redirects to a generic page ({response.url.path})"

    lead.link_status = LinkStatus.OK
    return lead, None


def is_generic_page(url: str, generic_paths: list[str]) -> bool:
    path = urlsplit(url).path.rstrip("/").lower()
    return any(path.endswith(p.rstrip("/").lower()) for p in generic_paths)
