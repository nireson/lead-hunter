"""Data models that flow through the pipeline.

RawLead  -> what a source returns (unstructured text plus a URL)
Lead     -> what the LLM extracts from a RawLead (structured, filterable)
"""

from __future__ import annotations

import hashlib
from datetime import UTC, date, datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class LeadType(StrEnum):
    FULLTIME = "fulltime"
    PARTTIME = "parttime"
    FREELANCE = "freelance"
    CONTRACT = "contract"
    CALL_FOR_PITCHES = "call_for_pitches"
    FELLOWSHIP = "fellowship"
    RFP = "rfp"
    GRANT = "grant"
    OTHER = "other"

    @property
    def label(self) -> str:
        return _LEAD_TYPE_LABELS.get(self.value, self.value.replace("_", " ").capitalize())


_LEAD_TYPE_LABELS = {
    "fulltime": "Full-time",
    "parttime": "Part-time",
    "call_for_pitches": "Call for pitches",
    "rfp": "RFP / bid",
}


class RemoteStatus(StrEnum):
    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"
    UNKNOWN = "unknown"

    @property
    def label(self) -> str:
        return self.value.capitalize()


class LinkStatus(StrEnum):
    OK = "ok"
    UNVERIFIED = "unverified"  # site blocked us (401/403/429), timed out, or returned 5xx
    ROBOTS = "robots_disallowed"  # robots.txt says don't fetch it, so we didn't
    NOT_CHECKED = "not_checked"

    @property
    def label(self) -> str:
        return _LINK_LABELS[self.value]


_LINK_LABELS = {
    "ok": "OK",
    "unverified": "Unverified",
    "robots_disallowed": "Blocked by robots.txt",
    "not_checked": "Not checked",
}


class PayUnit(StrEnum):
    """How a stated amount is paid. Time-based units are converted to $/hr in code."""

    HOUR = "hour"
    DAY = "day"
    WEEK = "week"
    MONTH = "month"
    YEAR = "year"
    WORD = "word"
    PIECE = "piece"  # per article, episode, project or other deliverable
    UNKNOWN = "unknown"


NOT_NAMED = "(not named in post)"
# Estimated rates above this are flagged in the workbook and sorted after real rates.
OUTLIER_HOURLY = 250.0


def _utcnow() -> datetime:
    return datetime.now(UTC)


class RawLead(BaseModel):
    """An unstructured item from a source, before the LLM has looked at it."""

    source: str  # human-readable source name from the config, e.g. "Mastodon #journojobs"
    source_type: str  # rss, mastodon, hackernews, ...
    url: str
    text: str
    title: str | None = None
    author: str | None = None
    published_at: datetime | None = None
    discovered_at: datetime = Field(default_factory=_utcnow)
    extra_urls: list[str] = Field(default_factory=list)
    roundup: bool = False  # a post that lists many opportunities (newsletter roundup)
    part_of: str | None = None  # parent fingerprint when a long roundup was split into parts
    part_total: int | None = None
    # Feed items with almost no text (a bid feed that carries only titles) get the text
    # of their posting page, read before the model sees them. Not part of the fingerprint.
    thin: bool = False
    page_text: str | None = None
    page_deadline: date | None = None
    # Structured fields from bid and grant sources (SAM.gov, NYC, LA, Grants.gov). A due
    # date from the source is checked in code before the model is called.
    due_date: date | None = None
    due_at: datetime | None = None  # when the source gives a time as well
    open_ended: bool = False  # the source says there is no fixed close date
    forecast: bool = False  # announced, not open for applications yet
    solicitation_id: str | None = None  # Sol#, PIN, opportunity number: amendments share it
    # The source lists only currently open items (LA RAMP), so how long ago one was
    # posted doesn't matter: the lookback window is not applied to it.
    open_listing: bool = False

    @property
    def fingerprint(self) -> str:
        """Stable hash used to skip leads we have already sent to the LLM."""
        digest = hashlib.sha256(f"{self.url}\n{self.text}".encode()).hexdigest()
        return digest[:16]


class Lead(BaseModel):
    """A structured opportunity extracted from a RawLead."""

    title: str
    organization: str
    lead_type: LeadType = LeadType.OTHER
    summary: str = ""
    url: str
    apply_url: str | None = None
    pay_text: str | None = None  # the pay wording quoted from the post
    pay_unit: PayUnit = PayUnit.UNKNOWN
    pay_hourly_min: float | None = None
    pay_hourly_max: float | None = None
    pay_estimated: bool = False  # True when $/hr depends on the model's guess at hours
    pay_basis: str | None = None  # how $/hr was worked out, e.g. "salary / 2,080 h"
    pay_stated: bool = False
    pay_amount: float | None = None  # a total with no hourly rate: award, contract, budget
    remote: RemoteStatus = RemoteStatus.UNKNOWN
    location: str | None = None
    deadline: date | None = None
    deadline_from_page: bool = False  # read in code from the posting page, not the model
    deadline_from_source: bool = False  # a structured due date from the source itself
    posted_on: date | None = None
    tags: list[str] = Field(default_factory=list)
    match_reason: str | None = None
    confidence: float = 0.5
    source: str = ""
    source_type: str = ""
    found_on: date = Field(default_factory=lambda: _utcnow().date())
    link_status: LinkStatus = LinkStatus.NOT_CHECKED
    raw_fingerprint: str | None = None

    @property
    def best_url(self) -> str:
        return self.apply_url or self.url

    @property
    def pay_outlier(self) -> bool:
        """An estimated rate high enough that it is more likely a misread than real pay."""
        return self.pay_estimated and (self.pay_hourly_max or 0) > OUTLIER_HOURLY


class Rejection(BaseModel):
    """A lead that was dropped, and why. Written to the 'Filtered out' sheet."""

    stage: str  # keywords, closed, repost, model, criteria, duplicate, link check
    reason: str
    title: str
    organization: str = ""
    source: str = ""
    url: str = ""


class SourceResult(BaseModel):
    """What one source returned during a run."""

    source: str
    leads: list[RawLead] = Field(default_factory=list)
    rejected: list[Rejection] = Field(default_factory=list)  # dropped by the source's keywords
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)  # read, but something looked off
    too_old: int = 0  # items the source had that were older than lookback_days
    over_limit: int = 0  # items inside the lookback cut by the source's limit
    undated: int = 0  # feed items with no date, which the lookback window can't screen
    seconds: float = 0.0


class SourceStats(BaseModel):
    leads: int = 0
    too_old: int = 0
    over_limit: int = 0
    undated: int = 0
    off_keywords: int = 0  # dropped by the source's own keywords
    error: str | None = None


class RunSummary(BaseModel):
    started_at: datetime = Field(default_factory=_utcnow)
    finished_at: datetime | None = None
    raw_leads: int = 0
    after_prefilter: int = 0
    closed_before_model: int = 0  # past their due date per the source, dropped before the model
    reposts_collapsed: int = 0  # amendments and re-posts folded into the newest notice
    after_seen_filter: int = 0
    sent_to_model: int = 0  # after llm.max_items_per_run
    thin_items: int = 0  # items with almost no text of their own
    thin_pages_read: int = 0  # ... whose posting page was read for the model
    extracted: int = 0
    after_criteria: int = 0
    after_dedupe: int = 0
    after_validation: int = 0
    by_source: dict[str, int] = Field(default_factory=dict)
    source_stats: dict[str, SourceStats] = Field(default_factory=dict)
    errors: list[str] = Field(default_factory=list)
    failed_sources: int = 0
    failed_batches: int = 0
    llm_model: str | None = None
    llm_input_tokens: int = 0
    llm_output_tokens: int = 0
    links_checked: bool = False
    link_ok: int = 0
    link_flagged: int = 0
    output_path: str | None = None
