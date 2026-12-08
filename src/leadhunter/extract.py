"""Turn raw text into structured leads with Claude.

The model reads a batch of raw leads and returns one JSON object per lead,
constrained by a JSON schema (structured outputs), so there is no fragile
"strip the markdown fence and hope" parsing. The model only *describes* each
lead; keep/drop decisions are made in ``filters.py``.
"""

from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path
from typing import Any, Protocol

from pydantic import BaseModel, Field, ValidationError

from leadhunter.config import Criteria, LLMSettings, Profile
from leadhunter.models import Lead, LeadType, RawLead, RemoteStatus
from leadhunter.text import truncate

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """\
You read raw posts collected from job boards, newsletters, feeds and social media,
and describe each one as structured data for a lead-finding tool.

What the user is looking for:
{profile}

For every input lead, return one result with the same index:
- is_opportunity: true only for a real, currently open job, gig, contract, fellowship,
  or call for pitches. Discussion posts, news, people seeking work, and ads for
  courses are not opportunities.
- relevant: true if it plausibly fits what the user is looking for.
- organization: the hiring organization or publication. Infer it from the text, the
  URL or the source name. If you truly cannot tell, set is_opportunity to false.
- url: the most specific link to this posting, chosen from source_url and extra_urls.
  Prefer a direct posting or application page over a newsletter or landing page.
- pay_hourly_min / pay_hourly_max: the stated pay converted to US dollars per hour.
  Annual salary: divide by 2080. Per-word or per-piece rates: estimate the hours a
  professional would spend and say how you converted in pay_text. Leave both null
  when pay is not stated; do not guess from the organization's reputation.
- pay_stated: true only when the post gives a concrete amount or range.
- remote: remote, hybrid, onsite, or unknown.
- dates use YYYY-MM-DD; use null when unknown.
- match_reason: one short sentence on why it does or does not fit.
- confidence: 0.0-1.0 that this is a real, open opportunity that fits. Vague social
  posts with no link: 0.5-0.7. Complete postings with a link: 0.8-1.0.

Describe what the post says. Do not invent details that are not in it."""

LEAD_TYPES = [t.value for t in LeadType]
REMOTE_VALUES = [r.value for r in RemoteStatus]


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    return {"anyOf": [schema, {"type": "null"}]}


RESULT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "index": {"type": "integer"},
        "is_opportunity": {"type": "boolean"},
        "relevant": {"type": "boolean"},
        "title": {"type": "string"},
        "organization": {"type": "string"},
        "lead_type": {"type": "string", "enum": LEAD_TYPES},
        "summary": {"type": "string"},
        "url": {"type": "string"},
        "apply_url": _nullable({"type": "string"}),
        "pay_text": _nullable({"type": "string"}),
        "pay_hourly_min": _nullable({"type": "number"}),
        "pay_hourly_max": _nullable({"type": "number"}),
        "pay_stated": {"type": "boolean"},
        "remote": {"type": "string", "enum": REMOTE_VALUES},
        "location": _nullable({"type": "string"}),
        "deadline": _nullable({"type": "string"}),
        "posted_on": _nullable({"type": "string"}),
        "tags": {"type": "array", "items": {"type": "string"}},
        "match_reason": {"type": "string"},
        "confidence": {"type": "number"},
    },
    "required": [
        "index",
        "is_opportunity",
        "relevant",
        "title",
        "organization",
        "lead_type",
        "summary",
        "url",
        "apply_url",
        "pay_text",
        "pay_hourly_min",
        "pay_hourly_max",
        "pay_stated",
        "remote",
        "location",
        "deadline",
        "posted_on",
        "tags",
        "match_reason",
        "confidence",
    ],
    "additionalProperties": False,
}

OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"results": {"type": "array", "items": RESULT_SCHEMA}},
    "required": ["results"],
    "additionalProperties": False,
}


class Extraction(BaseModel):
    """One model result, validated before it becomes a Lead."""

    index: int | None = None
    is_opportunity: bool
    relevant: bool = True
    title: str = ""
    organization: str = ""
    lead_type: LeadType = LeadType.OTHER
    summary: str = ""
    url: str = ""
    apply_url: str | None = None
    pay_text: str | None = None
    pay_hourly_min: float | None = None
    pay_hourly_max: float | None = None
    pay_stated: bool = False
    remote: RemoteStatus = RemoteStatus.UNKNOWN
    location: str | None = None
    deadline: str | None = None
    posted_on: str | None = None
    tags: list[str] = Field(default_factory=list)
    match_reason: str | None = None
    confidence: float = 0.5


def extraction_to_lead(item: Extraction, raw: RawLead) -> Lead | None:
    """Convert a model result into a Lead, or None if it is not a usable opportunity."""
    if not item.is_opportunity or not item.relevant:
        return None
    organization = item.organization.strip()
    if not organization or organization.lower() == "unknown":
        return None
    return Lead(
        title=item.title.strip() or (raw.title or "Untitled"),
        organization=organization,
        lead_type=item.lead_type,
        summary=item.summary.strip(),
        url=item.url.strip() or raw.url,
        apply_url=(item.apply_url or None),
        pay_text=item.pay_text,
        pay_hourly_min=item.pay_hourly_min,
        pay_hourly_max=item.pay_hourly_max,
        pay_stated=item.pay_stated,
        remote=item.remote,
        location=item.location,
        deadline=_parse_date(item.deadline),
        posted_on=_parse_date(item.posted_on)
        or (raw.published_at.date() if raw.published_at else None),
        tags=[t.strip().lower() for t in item.tags if t.strip()],
        match_reason=item.match_reason,
        confidence=max(0.0, min(1.0, item.confidence)),
        source=raw.source,
        source_type=raw.source_type,
        raw_fingerprint=raw.fingerprint,
    )


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


class Extractor(Protocol):
    input_tokens: int
    output_tokens: int

    async def extract(self, leads: list[RawLead]) -> list[Lead]: ...


class ExtractionAborted(RuntimeError):
    """Raised when the API rejects every request (bad key, unknown model)."""


class ClaudeExtractor:
    """Batches raw leads through the Anthropic Messages API."""

    def __init__(
        self,
        settings: LLMSettings,
        profile: Profile,
        criteria: Criteria,
        *,
        client: Any | None = None,
        today: date | None = None,
    ) -> None:
        if client is None:
            from anthropic import AsyncAnthropic

            client = AsyncAnthropic()  # reads ANTHROPIC_API_KEY from the environment
        self.client = client
        self.settings = settings
        self.today = today or date.today()
        self.system_prompt = SYSTEM_PROMPT.format(profile=_describe_profile(profile, criteria))
        self.input_tokens = 0
        self.output_tokens = 0

    async def extract(self, leads: list[RawLead]) -> list[Lead]:
        out: list[Lead] = []
        size = self.settings.batch_size
        for start in range(0, len(leads), size):
            batch = leads[start : start + size]
            out.extend(await self._extract_batch(batch))
            logger.info(
                "LLM batch %d: %d leads -> %d opportunities",
                start // size + 1,
                len(batch),
                len(out),
            )
        return out

    def build_user_message(self, leads: list[RawLead]) -> str:
        entries = [
            {
                "index": i,
                "source": lead.source,
                "source_url": lead.url,
                "title": lead.title,
                "author": lead.author,
                "published_at": lead.published_at.date().isoformat() if lead.published_at else None,
                "text": truncate(lead.text, self.settings.max_chars_per_lead),
                "extra_urls": lead.extra_urls[:8],
            }
            for i, lead in enumerate(leads)
        ]
        return (
            f"Today is {self.today.isoformat()}. Describe these {len(leads)} leads.\n\n"
            + json.dumps(entries, indent=1, ensure_ascii=False)
        )

    async def _extract_batch(self, leads: list[RawLead]) -> list[Lead]:
        from anthropic import (
            APIError,
            AuthenticationError,
            NotFoundError,
            PermissionDeniedError,
        )

        try:
            response = await self.client.messages.create(
                model=self.settings.model,
                max_tokens=self.settings.max_tokens,
                system=self.system_prompt,
                messages=[{"role": "user", "content": self.build_user_message(leads)}],
                output_config={
                    "effort": "low",
                    "format": {"type": "json_schema", "schema": OUTPUT_SCHEMA},
                },
            )
        except (AuthenticationError, PermissionDeniedError) as exc:
            raise ExtractionAborted(
                f"Claude API rejected the request ({exc.status_code}). "
                "Check that ANTHROPIC_API_KEY is set and valid."
            ) from exc
        except NotFoundError as exc:
            raise ExtractionAborted(
                f"Claude API returned 404 for model {self.settings.model!r}. "
                "Check llm.model in your config."
            ) from exc
        except APIError as exc:
            logger.error("Claude request failed for a batch of %d leads: %s", len(leads), exc)
            return []

        usage = getattr(response, "usage", None)
        if usage is not None:
            self.input_tokens += usage.input_tokens
            self.output_tokens += usage.output_tokens

        if response.stop_reason == "refusal":
            logger.warning("Claude declined a batch of %d leads; skipping it", len(leads))
            return []
        if response.stop_reason == "max_tokens":
            logger.warning("Batch output hit max_tokens; lower llm.batch_size")
            return []

        text = next((b.text for b in response.content if b.type == "text"), "")
        return parse_results(text, leads)


def parse_results(text: str, leads: list[RawLead]) -> list[Lead]:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        logger.error("Model returned invalid JSON: %s", exc)
        return []

    out: list[Lead] = []
    for position, raw_item in enumerate(payload.get("results", [])):
        try:
            item = Extraction.model_validate(raw_item)
        except ValidationError as exc:
            logger.warning("Skipping malformed result %d: %s", position, exc)
            continue
        index = item.index if item.index is not None else position
        if not 0 <= index < len(leads):
            continue
        lead = extraction_to_lead(item, leads[index])
        if lead is not None:
            out.append(lead)
    return out


def _describe_profile(profile: Profile, criteria: Criteria) -> str:
    lines = [profile.name]
    if profile.description.strip():
        lines.append(profile.description.strip())
    if criteria.min_hourly_rate is not None:
        lines.append(
            f"Pay matters: the user wants roughly ${criteria.min_hourly_rate:.0f}/hour or more."
        )
    if criteria.remote_only:
        lines.append("Only remote work is useful.")
    return "\n".join(lines)


class ReplayExtractor:
    """Serves recorded extractions keyed by source URL. Used by the demo and tests."""

    def __init__(self, recordings: dict[str, dict[str, Any] | None]) -> None:
        self.recordings = recordings
        self.input_tokens = 0
        self.output_tokens = 0

    @classmethod
    def from_file(cls, path: Path) -> ReplayExtractor:
        return cls(json.loads(path.read_text(encoding="utf-8")))

    async def extract(self, leads: list[RawLead]) -> list[Lead]:
        out: list[Lead] = []
        for lead in leads:
            recorded = self.recordings.get(lead.url)
            if recorded is None:
                continue
            lead_obj = extraction_to_lead(Extraction.model_validate(recorded), lead)
            if lead_obj is not None:
                out.append(lead_obj)
        return out
