"""Deterministic filters that run before and after the LLM.

The LLM's job is to read messy text and fill in structured fields. Decisions
about what to keep happen here, in plain code, so they are testable and the
thresholds in the config mean exactly what they say.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import datetime
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from leadhunter.config import Criteria
from leadhunter.models import Lead, RawLead, RemoteStatus

TRACKING_PARAMS = re.compile(r"^(utm_.*|ref|ref_src|source|fbclid|gclid|mc_cid|mc_eid)$", re.I)


# --- before the LLM ------------------------------------------------------------


def prefilter(leads: Iterable[RawLead], criteria: Criteria, cutoff: datetime) -> list[RawLead]:
    """Drop old leads and apply include/exclude keywords. Cheap, so it runs first."""
    include = keyword_pattern(criteria.include_keywords)
    exclude = keyword_pattern(criteria.exclude_keywords)
    kept: list[RawLead] = []
    for lead in leads:
        if lead.published_at is not None and lead.published_at < cutoff:
            continue
        haystack = f"{lead.title or ''}\n{lead.text}"
        if include is not None and not include.search(haystack):
            continue
        if exclude is not None and exclude.search(haystack):
            continue
        kept.append(lead)
    return kept


def keyword_pattern(keywords: list[str]) -> re.Pattern[str] | None:
    """Case-insensitive whole-word match for any keyword ("ai" won't match "said")."""
    cleaned = [k.strip() for k in keywords if k.strip()]
    if not cleaned:
        return None
    alternatives = "|".join(re.escape(k) for k in sorted(cleaned, key=len, reverse=True))
    return re.compile(rf"(?<!\w)(?:{alternatives})(?!\w)", re.IGNORECASE)


def dedupe_raw(leads: Iterable[RawLead]) -> list[RawLead]:
    """Collapse the same item seen via several feeds (e.g. sister job boards)."""
    seen: set[str] = set()
    unique: list[RawLead] = []
    for lead in leads:
        key = normalize_url(lead.url)
        if key not in seen:
            seen.add(key)
            unique.append(lead)
    return unique


# --- after the LLM -------------------------------------------------------------


def meets_criteria(lead: Lead, criteria: Criteria) -> tuple[bool, str]:
    """Return (keep, reason). The reason is useful in logs and tests."""
    if lead.confidence < criteria.min_confidence:
        return False, f"confidence {lead.confidence:.2f} < {criteria.min_confidence}"
    if criteria.lead_types and lead.lead_type not in criteria.lead_types:
        return False, f"type {lead.lead_type} not wanted"
    if criteria.remote_only and lead.remote in (RemoteStatus.ONSITE, RemoteStatus.HYBRID):
        return False, f"not remote ({lead.remote})"
    if criteria.min_hourly_rate is not None:
        best_rate = lead.pay_hourly_max or lead.pay_hourly_min
        if best_rate is None:
            if not criteria.include_unknown_pay:
                return False, "pay unknown"
        elif best_rate < criteria.min_hourly_rate:
            # A range clears the bar if its top end does.
            return False, f"pay ${best_rate:.0f}/hr < ${criteria.min_hourly_rate:.0f}/hr"
    return True, "ok"


def dedupe_leads(leads: Iterable[Lead]) -> list[Lead]:
    """Merge leads that point at the same posting, keeping the most confident copy."""
    best: dict[str, Lead] = {}
    order: list[str] = []
    by_url: dict[str, str] = {}
    for lead in leads:
        url_key = normalize_url(lead.best_url)
        key = by_url.get(url_key) or identity_key(lead)
        existing = best.get(key)
        if existing is None:
            order.append(key)
            best[key] = lead
        elif lead.confidence > existing.confidence:
            best[key] = lead
        by_url[url_key] = key
    return [best[k] for k in order]


def identity_key(lead: Lead) -> str:
    return f"{_squash(lead.title)}|{_squash(lead.organization)}"


def normalize_url(url: str) -> str:
    """Lowercase scheme/host, drop tracking params, fragments and trailing slashes."""
    parts = urlsplit(url.strip())
    query = urlencode(
        sorted((k, v) for k, v in parse_qsl(parts.query) if not TRACKING_PARAMS.match(k))
    )
    path = parts.path.rstrip("/")
    host = parts.netloc.lower().removeprefix("www.")
    return urlunsplit((parts.scheme.lower() or "https", host, path, query, ""))


def _squash(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()
