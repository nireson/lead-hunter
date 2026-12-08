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
    OTHER = "other"

    @property
    def label(self) -> str:
        return _LEAD_TYPE_LABELS.get(self.value, self.value.replace("_", " ").capitalize())


_LEAD_TYPE_LABELS = {
    "fulltime": "Full-time",
    "parttime": "Part-time",
    "call_for_pitches": "Call for pitches",
}


class RemoteStatus(StrEnum):
    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"
    UNKNOWN = "unknown"


class LinkStatus(StrEnum):
    OK = "ok"
    UNVERIFIED = "unverified"  # site blocked us (401/403/429) or timed out
    ROBOTS = "robots_disallowed"  # robots.txt says don't fetch it, so we didn't
    NOT_CHECKED = "not_checked"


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
    pay_text: str | None = None
    pay_hourly_min: float | None = None
    pay_hourly_max: float | None = None
    pay_stated: bool = False
    remote: RemoteStatus = RemoteStatus.UNKNOWN
    location: str | None = None
    deadline: date | None = None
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


class SourceResult(BaseModel):
    """What one source returned during a run."""

    source: str
    leads: list[RawLead] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    seconds: float = 0.0


class RunSummary(BaseModel):
    started_at: datetime = Field(default_factory=_utcnow)
    finished_at: datetime | None = None
    raw_leads: int = 0
    after_prefilter: int = 0
    after_seen_filter: int = 0
    extracted: int = 0
    after_criteria: int = 0
    after_dedupe: int = 0
    after_validation: int = 0
    by_source: dict[str, int] = Field(default_factory=dict)
    errors: list[str] = Field(default_factory=list)
    llm_input_tokens: int = 0
    llm_output_tokens: int = 0
    output_path: str | None = None
