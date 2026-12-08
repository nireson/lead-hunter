"""Deterministic filters that run before and after the LLM.

The LLM's job is to read messy text and fill in structured fields. Decisions
about what to keep happen here, in plain code, so they are testable and the
thresholds in the config mean exactly what they say.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date, datetime
from difflib import SequenceMatcher
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from leadhunter.config import Criteria
from leadhunter.duedates import closed_reason, stale_forecast_reason
from leadhunter.models import NOT_NAMED, Lead, RawLead, Rejection, RemoteStatus
from leadhunter.text import clean_title, find_urls, split_text

TRACKING_PARAMS = re.compile(r"^(utm_.*|fbclid|gclid|mc_cid|mc_eid)$", re.I)


# --- before the LLM ------------------------------------------------------------


def prefilter(
    leads: Iterable[RawLead],
    criteria: Criteria,
    cutoff: datetime,
    rejected: list[Rejection] | None = None,
    *,
    now: datetime | None = None,
) -> list[RawLead]:
    """Drop old, closed and stale items and apply include/exclude keywords.

    Cheap, so it runs before the model. With ``now`` given, an item whose source
    gives a due date that has passed is dropped here ("closed 2026-12-04, per
    source"), as is a grant forecast that was announced long ago and never opened.
    """
    include = keyword_pattern(criteria.include_keywords)
    exclude = keyword_pattern(criteria.exclude_keywords)
    kept: list[RawLead] = []
    for lead in leads:
        reason = None
        stage = "keywords"
        haystack = f"{lead.title or ''}\n{lead.text}"
        if now is not None and (
            stale := stale_forecast_reason(lead, now, criteria.max_forecast_age_days)
        ):
            reason, stage = stale, "closed"
        elif lead.published_at is not None and lead.published_at < cutoff and not lead.open_listing:
            reason = f"posted {lead.published_at.date()}, before the lookback window"
        elif (
            now is not None
            and criteria.drop_past_deadlines
            and (closed := closed_reason(lead, now))
        ):
            reason, stage = closed, "closed"
        elif include is not None and not include.search(haystack):
            reason = "none of include_keywords appear"
        elif exclude is not None and not lead.roundup and (match := exclude.search(haystack)):
            # Roundups list dozens of items; one "volunteer" call shouldn't sink the rest.
            # Their leads are checked against exclude_keywords after extraction instead.
            reason = f"contains excluded keyword '{match.group(0)}'"
        if reason is None:
            kept.append(lead)
        elif rejected is not None:
            rejected.append(_raw_rejection(lead, stage, reason))
    return kept


def _raw_rejection(lead: RawLead, stage: str, reason: str) -> Rejection:
    title = clean_title(lead.title or lead.text.split("\n", 1)[0][:80])
    return Rejection(
        stage=stage,
        reason=reason,
        title=title,
        organization=lead.author or "",
        source=lead.source,
        url=lead.url,
    )


# "Bid Extension: ...", "Correction: ...", "Amendment 2 - ...", and SAM.gov's product or
# service code prefix ("Z1DZ--", "S208--"), none of which change which bid it is.
_REPOST_PREFIX = re.compile(
    r"^\s*(?:(?:bid extension(?:\s*#?\d+)?|correction|amendment(?:\s*#?\s*\d+)?|amended"
    r"|addendum(?:\s*#?\d+)?|re-?bid|re-?posted|re-?issued?|update[d]?|revised)\s*[:\-\u2013]\s*"
    r"|[A-Z0-9]{1,6}\s*--\s*)",
    re.I,
)
REPOST_SIMILARITY = 0.5
# SAM.gov notices that had to be republished get a "1-" in front of the same number
# ("1305M327Q0055" -> "1-1305M327Q0055"), seen in the 2026-12-08 extract.
_REPUBLISHED = re.compile(r"^\d{1,2}-(?=[A-Za-z0-9]{8,}$)")


def solicitation_key(value: str | None) -> str:
    return _squash(_REPUBLISHED.sub("", (value or "").strip()))


def related_ids(a: str, b: str) -> bool:
    """Ids that allow two same-titled notices to be one bid.

    Either notice has no number, or the numbers differ only in the last two
    characters: the VA posted Riverside National Cemetery grounds maintenance as
    36C78626R501200012, ...13, ...14 and ...15. Two offices of one department that
    both post "Grounds Maintenance Services" under unrelated numbers stay separate.
    """
    if not a or not b or a == b:
        return True
    if len(a) != len(b) or len(a) < 6:
        return False
    return a[:-2] == b[:-2]


def similar_titles(a: str, b: str) -> bool:
    """Same bid in different words: close spelling, or most words of the shorter shared.

    "NWS WFO Hanford (HNX) Landscaping Services" and "Landscaping services for the
    National Weather Service (NWS) Weather Forecast Office HNX in Hanford, CA" share
    5 of the first title's 6 words, though their spelling ratio is low.
    """
    if not a or not b:
        return False
    if SequenceMatcher(None, a, b).ratio() >= REPOST_SIMILARITY:
        return True
    words_a = {w for w in a.split() if len(w) >= 3}
    words_b = {w for w in b.split() if len(w) >= 3}
    if not words_a or not words_b:
        return False
    return len(words_a & words_b) / min(len(words_a), len(words_b)) >= 0.6


def base_title(title: str) -> str:
    """A notice title without re-post prefixes, squashed for comparison."""
    previous = None
    while previous != title:
        previous, title = title, _REPOST_PREFIX.sub("", title, count=1)
    return _squash(title)


def collapse_reposts(
    leads: Iterable[RawLead], rejected: list[Rejection] | None = None
) -> list[RawLead]:
    """Fold amendments and re-posts of the same solicitation into the newest notice.

    Bid lists post the same solicitation again when it changes: SAM.gov adds a row
    per amendment under the same solicitation number, and NYC's City Record runs
    "Bid Extension:" and "Correction:" notices. Each would otherwise become its own
    lead with its own (possibly superseded) due date. Two items are the same
    solicitation when they come from the same source and either share a
    solicitation number and have similar titles (numbers get reused for unrelated
    bids, so the title check matters), or have the same agency and title once
    prefixes like "Bid Extension:" are removed and no numbers that say otherwise
    (see ``related_ids``). The newest notice is kept, because
    it carries the current due date.
    """
    items = list(leads)
    groups: dict[int, list[int]] = {}
    owner: list[int] = list(range(len(items)))
    by_id: dict[tuple[str, str], list[int]] = {}
    by_title: dict[tuple[str, str, str], int] = {}
    for i, lead in enumerate(items):
        if lead.source_type in ("rss", "substack", "mastodon", "hackernews"):
            continue  # feeds and posts are handled by dedupe_raw
        title = base_title(lead.title or "")
        match: int | None = None
        sol = solicitation_key(lead.solicitation_id)
        if sol:
            for j in by_id.get((lead.source, sol), []):
                if similar_titles(title, base_title(items[j].title or "")):
                    match = owner[j]
                    break
            by_id.setdefault((lead.source, sol), []).append(i)
        if match is None and title:
            same = by_title.get((lead.source, _squash(lead.author or ""), title))
            if same is not None and related_ids(sol, solicitation_key(items[same].solicitation_id)):
                match = owner[same]
        if match is None:
            by_title.setdefault((lead.source, _squash(lead.author or ""), title), i)
            groups[i] = [i]
        else:
            owner[i] = match
            groups[match].append(i)
    if not groups:
        return items
    out: list[RawLead] = []
    for i, lead in enumerate(items):
        if i in groups:
            members = [items[k] for k in groups[i]]
            newest = max(members, key=_notice_order)
            out.append(newest)
            for other in members:
                if other is newest or rejected is None:
                    continue
                posted = newest.published_at.date().isoformat() if newest.published_at else "?"
                ref = f" ({newest.solicitation_id})" if newest.solicitation_id else ""
                rejected.append(
                    _raw_rejection(
                        other,
                        "repost",
                        f"earlier notice of the same solicitation{ref}; kept the newest, "
                        f"posted {posted}",
                    )
                )
        elif owner[i] == i:  # feed items pass straight through
            out.append(lead)
    return out


def _notice_order(lead: RawLead) -> tuple[float, float]:
    posted = lead.published_at.timestamp() if lead.published_at else 0.0
    due = float(lead.due_date.toordinal()) if lead.due_date else 0.0
    return (posted, due)


def keyword_pattern(keywords: list[str]) -> re.Pattern[str] | None:
    """Case-insensitive whole-word match for any keyword ("ai" won't match "said")."""
    cleaned = [k.strip() for k in keywords if k.strip()]
    if not cleaned:
        return None
    alternatives = "|".join(re.escape(k) for k in sorted(cleaned, key=len, reverse=True))
    return re.compile(rf"(?<!\w)(?:{alternatives})(?!\w)", re.IGNORECASE)


def dedupe_raw(leads: Iterable[RawLead], rejected: list[Rejection] | None = None) -> list[RawLead]:
    """Collapse the same item seen via several feeds (e.g. sister job boards).

    Feed items are also matched on title plus the start of the body within a
    source, which catches boards that re-post the same job under a new URL
    (``.../job-name-1``). The body is part of the key because procurement and
    government feeds reuse generic titles ("Request for Proposals", "Notice of
    Closed Meeting") for documents that are not the same.
    """
    seen: set[str] = set()
    unique: list[RawLead] = []
    for lead in leads:
        keys = {normalize_url(lead.url)}
        if lead.source_type == "rss" and lead.title:
            body = _squash(lead.text.removeprefix(lead.title))[:300]
            keys.add(f"{lead.source}|{_squash(lead.title)}|{body}")
        elif lead.source_type == "mastodon":
            # Job bots post the same text again under a new status URL.
            keys.add(f"{lead.source}|{lead.author or ''}|{_squash(lead.text)[:300]}")
        if keys & seen:
            if rejected is not None:
                rejected.append(
                    _raw_rejection(
                        lead, "duplicate", "same post collected twice (another source or a repost)"
                    )
                )
            continue
        seen |= keys
        unique.append(lead)
    return unique


def split_roundups(leads: Iterable[RawLead], chunk_chars: int) -> list[RawLead]:
    """Split long roundup posts into parts the model can read and answer in one go.

    A weekly newsletter can list a hundred calls for pitches. Sent whole, the
    text would be cut off and the reply would overflow max_tokens, so each
    part goes to the model separately and every item in it becomes a lead.
    """
    out: list[RawLead] = []
    for lead in leads:
        parts = split_text(lead.text, chunk_chars) if lead.roundup else [lead.text]
        if len(parts) == 1:
            out.append(lead)
            continue
        for i, part in enumerate(parts, 1):
            out.append(
                lead.model_copy(
                    update={
                        "text": f"(Part {i} of {len(parts)} of this post)\n\n{part}",
                        "extra_urls": find_urls(part)[:40],
                        "part_of": lead.fingerprint,
                        "part_total": len(parts),
                    }
                )
            )
    return out


# --- after the LLM -------------------------------------------------------------


def meets_criteria(lead: Lead, criteria: Criteria, today: date | None = None) -> tuple[bool, str]:
    """Return (keep, reason). The reason is useful in logs and tests."""
    exclude = keyword_pattern(criteria.exclude_keywords)
    text = f"{lead.title}\n{lead.summary}\n{lead.pay_text or ''}"
    if exclude is not None and (match := exclude.search(text)):
        return False, f"contains excluded keyword '{match.group(0)}'"
    if lead.confidence < criteria.min_confidence:
        return False, f"confidence {lead.confidence:.2f} < {criteria.min_confidence}"
    if criteria.lead_types and lead.lead_type not in criteria.lead_types:
        return False, f"type {lead.lead_type.label} not wanted"
    if (
        criteria.drop_past_deadlines
        and lead.deadline is not None
        and lead.deadline < (today or date.today())
    ):
        # The prompt asks the model to skip closed posts, but a deadline is a date
        # comparison, so it is checked here where it can be trusted and tested.
        where = ", read from the posting page" if lead.deadline_from_page else ""
        return False, f"deadline passed ({lead.deadline.isoformat()}{where})"
    if criteria.remote_only and lead.remote in (RemoteStatus.ONSITE, RemoteStatus.HYBRID):
        return False, f"not remote ({lead.remote})"
    if criteria.min_hourly_rate is not None:
        best_rate = lead.pay_hourly_max or lead.pay_hourly_min
        if best_rate is None:
            if not criteria.include_unknown_pay:
                return False, "pay unknown"
        elif best_rate < criteria.min_hourly_rate:
            # A range clears the bar if its top end does.
            stated = f" (post says: {lead.pay_text})" if lead.pay_text else ""
            return False, f"pay ${best_rate:.0f}/hr < ${criteria.min_hourly_rate:.0f}/hr{stated}"
    return True, "ok"


def dedupe_leads(leads: Iterable[Lead], rejected: list[Rejection] | None = None) -> list[Lead]:
    """Merge leads that point at the same posting, keeping the most confident copy."""
    best: dict[str, Lead] = {}
    order: list[str] = []
    by_url: dict[str, str] = {}
    for lead in leads:
        url_key = normalize_url(lead.best_url)
        # Two "Editor" posts from unnamed employers are different jobs: match those by URL.
        fallback = url_key if lead.organization == NOT_NAMED else identity_key(lead)
        key = by_url.get(url_key) or fallback
        existing = best.get(key)
        if existing is None:
            order.append(key)
            best[key] = lead
        else:
            keep, drop = (
                (lead, existing)
                if lead.confidence > existing.confidence
                else (
                    existing,
                    lead,
                )
            )
            best[key] = keep
            if rejected is not None:
                rejected.append(lead_rejection(drop, "duplicate", f"same as {keep.source} copy"))
        by_url[url_key] = key
    return [best[k] for k in order]


def lead_rejection(lead: Lead, stage: str, reason: str) -> Rejection:
    return Rejection(
        stage=stage,
        reason=reason,
        title=lead.title,
        organization=lead.organization,
        source=lead.source,
        url=lead.best_url,
    )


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


def strip_tracking(url: str) -> str:
    """Remove utm_* and similar tracking parameters, leaving the URL otherwise intact."""
    parts = urlsplit(url.strip())
    if not parts.query:
        return url.strip()
    pairs = parse_qsl(parts.query, keep_blank_values=True)
    kept = [(k, v) for k, v in pairs if not TRACKING_PARAMS.match(k)]
    if len(kept) == len(pairs):
        return url.strip()
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(kept), parts.fragment))


def _squash(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()
