"""Check that each lead's link still works and points at a specific posting."""

from __future__ import annotations

import asyncio
import logging
from urllib.parse import urlsplit

import httpx

from leadhunter.config import ValidationSettings
from leadhunter.http import PoliteClient, RobotsDisallowed
from leadhunter.models import Lead, LinkStatus

logger = logging.getLogger(__name__)

# Status codes that usually mean "we don't serve bots", not "this page is gone".
BLOCKED_STATUSES = {401, 403, 429}


async def validate_leads(
    leads: list[Lead], client: PoliteClient, settings: ValidationSettings
) -> list[Lead]:
    """Return the leads worth keeping, each with ``link_status`` filled in.

    Dropped: dead links (404, 410 and other 4xx) and links that redirect to a
    generic careers page. Kept but flagged: links we were blocked from, that
    timed out or returned 5xx (the site may just be briefly down), or that
    robots.txt told us not to fetch.
    """
    results = await asyncio.gather(*(_check(lead, client, settings) for lead in leads))
    kept = [lead for lead, keep in results if keep]
    logger.info("Link check: kept %d of %d", len(kept), len(leads))
    return kept


async def _check(
    lead: Lead, client: PoliteClient, settings: ValidationSettings
) -> tuple[Lead, bool]:
    url = lead.best_url
    try:
        response = await client.get(url)
    except RobotsDisallowed:
        lead.link_status = LinkStatus.ROBOTS
        return lead, True
    except httpx.TimeoutException:
        lead.link_status = LinkStatus.UNVERIFIED
        return lead, True
    except httpx.HTTPError as exc:
        logger.debug("Dropping %s: %s", url, exc)
        return lead, False

    if response.status_code in BLOCKED_STATUSES or response.status_code >= 500:
        lead.link_status = LinkStatus.UNVERIFIED
        return lead, True
    if response.status_code >= 400:
        logger.debug("Dropping %s: HTTP %s", url, response.status_code)
        return lead, False
    if is_generic_page(str(response.url), settings.generic_paths):
        logger.debug("Dropping %s: lands on generic page %s", url, response.url)
        return lead, False

    lead.link_status = LinkStatus.OK
    return lead, True


def is_generic_page(url: str, generic_paths: list[str]) -> bool:
    path = urlsplit(url).path.rstrip("/").lower()
    return any(path.endswith(p.rstrip("/").lower()) for p in generic_paths)
