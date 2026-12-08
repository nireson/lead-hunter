"""Turn raw text into structured leads with an LLM.

The model reads a batch of raw leads and returns JSON constrained by a JSON
schema (structured outputs), so there is no fragile "strip the markdown fence
and hope" parsing. The model only *describes* each lead: it quotes the pay
wording and names the unit, and the conversion to dollars per hour happens
here in code. Keep/drop decisions on pay, remote work and lead type are made
in ``filters.py``, not in the prompt.

Two backends share the same prompt and schema:

* ``ClaudeExtractor`` uses the Anthropic Messages API.
* ``OpenAICompatExtractor`` talks to any OpenAI-compatible ``/chat/completions``
  endpoint, including a local Ollama server, so no cloud key is required.
"""

from __future__ import annotations

import json
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from leadhunter.config import Criteria, LLMSettings, Profile
from leadhunter.models import NOT_NAMED, Lead, LeadType, PayUnit, RawLead, Rejection, RemoteStatus
from leadhunter.text import truncate

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """\
You read raw posts collected from job boards, newsletters, feeds and social media,
and describe each one as structured data for a lead-finding tool.

What the user is looking for:
{profile}

(Any location, remote-work or pay preference above is applied later by the tool from
your structured fields. Do not use it to reject or down-rate anything.)

Return results that carry the index of the input they came from:
- Normally one result per input.
- If an input has "roundup": true, or plainly lists several separate openings (a
  newsletter roundup of calls for pitches, a list of grants), return one result per
  opening, all with that input's index. Give each its own title, organization and url.

Fields:
- is_opportunity: true for a real, currently open job, gig, contract, RFP or bid,
  grant, fellowship, or call for pitches, wherever it is and whatever it pays.
  Discussion posts, news, people seeking work, and ads for courses are not
  opportunities. Location, remote status and pay never make this false.
- work_fits: true if the kind of work (the field, the skills, the role) plausibly fits
  what the user is looking for. Answer as if location, remote status, pay and
  employment type did not exist: the tool filters on those itself, using the remote,
  pay and lead_type fields. An onsite reporting job fits a reporter.
- organization: the hiring organization, publication or agency, as named in the post
  or its URL. If it is not named, use "" (never a placeholder like "Unnamed").
- url: the most specific link to this opening, chosen from source_url and extra_urls.
  Prefer a direct posting or application page over a newsletter or landing page.
- pay_text: the pay wording copied exactly from the post, or null if none is given.
- pay_min / pay_max: the numbers in that wording (e.g. 95000 and 120000), no math.
  Use the same number for both when one amount is given. Null when pay is not stated.
- pay_currency: ISO code such as USD, EUR, GBP; null when pay is not stated.
- pay_unit: what the amount is per: hour, day, week, month, year, word, piece (an
  article, episode, project or other deliverable), or unknown.
- est_words_per_piece: for per-word pay, the piece length (stated, or a typical length
  for that kind of piece). Otherwise null.
- est_hours_per_piece: for per-word or per-piece pay, your estimate of the hours a
  professional would spend on one piece, including reporting. Always fill this in when
  pay_unit is word or piece (e.g. 8 for a 1,200-word reported article). Otherwise null.
- remote: remote, hybrid, onsite, or unknown.
- dates use YYYY-MM-DD; use null when unknown.
- match_reason: one short sentence on why the work does or does not fit.
- confidence: 0.0-1.0 that this is a real, open opportunity. Vague social posts with no
  link: 0.5-0.7. Complete postings with a link: 0.8-1.0.

Describe what the post says. Do not invent details that are not in it."""

LEAD_TYPES = [t.value for t in LeadType]
REMOTE_VALUES = [r.value for r in RemoteStatus]
PAY_UNITS = [u.value for u in PayUnit]

# Hours per unit for time-based pay. 2,080 = 40 hours x 52 weeks.
HOURS_PER_UNIT = {
    PayUnit.HOUR: 1.0,
    PayUnit.DAY: 8.0,
    PayUnit.WEEK: 40.0,
    PayUnit.MONTH: 2080.0 / 12,
    PayUnit.YEAR: 2080.0,
}
_BASIS = {
    PayUnit.HOUR: "hourly rate",
    PayUnit.DAY: "day rate / 8 h",
    PayUnit.WEEK: "weekly / 40 h",
    PayUnit.MONTH: "monthly x 12 / 2,080 h",
    PayUnit.YEAR: "salary / 2,080 h",
}
DEFAULT_WORDS_PER_PIECE = 1000
# Fallbacks when the model gives no hour estimate: about 125 finished words per hour
# of reporting and writing, and a working day for a piece of unknown length.
DEFAULT_WORDS_PER_HOUR = 125
DEFAULT_HOURS_PER_PIECE = 8.0


def _nullable(schema: dict[str, Any]) -> dict[str, Any]:
    return {"anyOf": [schema, {"type": "null"}]}


RESULT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "index": {"type": "integer"},
        "is_opportunity": {"type": "boolean"},
        "work_fits": {"type": "boolean"},
        "title": {"type": "string"},
        "organization": {"type": "string"},
        "lead_type": {"type": "string", "enum": LEAD_TYPES},
        "summary": {"type": "string"},
        "url": {"type": "string"},
        "apply_url": _nullable({"type": "string"}),
        "pay_text": _nullable({"type": "string"}),
        "pay_min": _nullable({"type": "number"}),
        "pay_max": _nullable({"type": "number"}),
        "pay_currency": _nullable({"type": "string"}),
        "pay_unit": {"type": "string", "enum": PAY_UNITS},
        "est_words_per_piece": _nullable({"type": "number"}),
        "est_hours_per_piece": _nullable({"type": "number"}),
        "remote": {"type": "string", "enum": REMOTE_VALUES},
        "location": _nullable({"type": "string"}),
        "deadline": _nullable({"type": "string"}),
        "posted_on": _nullable({"type": "string"}),
        "tags": {"type": "array", "items": {"type": "string"}},
        "match_reason": {"type": "string"},
        "confidence": {"type": "number"},
    },
    "additionalProperties": False,
}
RESULT_SCHEMA["required"] = list(RESULT_SCHEMA["properties"])

OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"results": {"type": "array", "items": RESULT_SCHEMA}},
    "required": ["results"],
    "additionalProperties": False,
}


class Extraction(BaseModel):
    """One model result, validated before it becomes a Lead."""

    model_config = ConfigDict(extra="ignore")

    index: int | None = None
    is_opportunity: bool
    work_fits: bool = True
    title: str = ""
    organization: str = ""
    lead_type: LeadType = LeadType.OTHER
    summary: str = ""
    url: str = ""
    apply_url: str | None = None
    pay_text: str | None = None
    pay_min: float | None = None
    pay_max: float | None = None
    pay_currency: str | None = None
    pay_unit: PayUnit = PayUnit.UNKNOWN
    est_words_per_piece: float | None = None
    est_hours_per_piece: float | None = None
    remote: RemoteStatus = RemoteStatus.UNKNOWN
    location: str | None = None
    deadline: str | None = None
    posted_on: str | None = None
    tags: list[str] = Field(default_factory=list)
    match_reason: str | None = None
    confidence: float = 0.5


@dataclass
class Pay:
    stated: bool = False
    text: str | None = None
    unit: PayUnit = PayUnit.UNKNOWN
    hourly_min: float | None = None
    hourly_max: float | None = None
    estimated: bool = False
    basis: str | None = None


def normalize_pay(item: Extraction) -> Pay:
    """Convert the amounts the model read into USD per hour, in code."""
    low, high = item.pay_min, item.pay_max
    if low is None and high is None:
        return Pay()
    low = low if low is not None else high
    high = high if high is not None else low
    assert low is not None and high is not None
    low, high = min(low, high), max(low, high)
    pay = Pay(stated=True, text=(item.pay_text or "").strip() or None, unit=item.pay_unit)

    currency = (item.pay_currency or "USD").upper()
    if currency not in ("USD", "US$", "$"):
        pay.basis = f"{currency}; not converted"
        return pay

    unit = item.pay_unit
    if unit in HOURS_PER_UNIT:
        hours = HOURS_PER_UNIT[unit]
        pay.hourly_min, pay.hourly_max = low / hours, high / hours
        pay.basis = _BASIS[unit]
    elif unit in (PayUnit.WORD, PayUnit.PIECE):
        words = item.est_words_per_piece or DEFAULT_WORDS_PER_PIECE
        hours = item.est_hours_per_piece
        source = "estimate"
        if not hours or hours <= 0:
            source = "default estimate"
            hours = (
                max(2.0, round(words / DEFAULT_WORDS_PER_HOUR))
                if unit is PayUnit.WORD or item.est_words_per_piece
                else DEFAULT_HOURS_PER_PIECE
            )
        if unit is PayUnit.WORD:
            pay.hourly_min, pay.hourly_max = low * words / hours, high * words / hours
            pay.basis = f"per word x ~{words:,.0f} words / ~{hours:g} h ({source})"
        else:
            pay.hourly_min, pay.hourly_max = low / hours, high / hours
            pay.basis = f"per piece / ~{hours:g} h ({source})"
        pay.estimated = True
    else:
        pay.basis = "unit unclear; not converted"
    return pay


def extraction_to_lead(item: Extraction, raw: RawLead) -> Lead | Rejection:
    """Convert a model result into a Lead, or a Rejection saying why it isn't one."""
    first_line = raw.text.strip().split("\n", 1)[0]
    title = item.title.strip() or raw.title or truncate(first_line, 80) or "Untitled"
    organization = item.organization.strip()

    def reject(reason: str) -> Rejection:
        return Rejection(
            stage="model",
            reason=reason,
            title=title,
            organization=organization,
            source=raw.source,
            url=item.url.strip() or raw.url,
        )

    if not item.is_opportunity:
        return reject(f"not an open opportunity: {item.match_reason or 'no reason given'}")
    if not item.work_fits:
        return reject(f"not the kind of work you described: {item.match_reason or ''}".rstrip())
    if _PLACEHOLDER_ORG.search(organization):
        # Thin feeds (title and city only) often don't name the employer. The posting
        # link still works, so keep the lead and say so rather than inventing a name.
        organization = ""
    pay = normalize_pay(item)
    return Lead(
        title=title,
        organization=organization or NOT_NAMED,
        lead_type=item.lead_type,
        summary=item.summary.strip(),
        url=_absolute(item.url) or raw.url,
        apply_url=_absolute(item.apply_url),
        pay_text=pay.text,
        pay_unit=pay.unit,
        pay_hourly_min=_round(pay.hourly_min),
        pay_hourly_max=_round(pay.hourly_max),
        pay_estimated=pay.estimated,
        pay_basis=pay.basis,
        pay_stated=pay.stated,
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


_PLACEHOLDER_ORG = re.compile(
    r"^(unknown|n/?a|none|not (specified|stated|named)|unnamed\b.*)$|\(unnamed\)", re.I
)


def _absolute(url: str | None) -> str | None:
    """Keep only full http(s) URLs; models sometimes return '' or a bare path."""
    url = (url or "").strip()
    return url if url.startswith(("http://", "https://")) and "://" in url[:8] else None


def _round(value: float | None) -> float | None:
    return None if value is None else round(value, 2)


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        return None


@dataclass
class Parsed:
    leads: list[Lead] = field(default_factory=list)
    rejected: list[Rejection] = field(default_factory=list)
    valid: bool = True


def parse_results(text: str, leads: list[RawLead]) -> Parsed:
    """Parse the model's JSON. ``valid`` is False when the reply wasn't usable at all."""
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        logger.info("Model returned invalid JSON: %s", exc)
        return Parsed(valid=False)
    if not isinstance(payload, dict) or not isinstance(payload.get("results"), list):
        return Parsed(valid=False)

    out = Parsed()
    answered: set[int] = set()
    for position, raw_item in enumerate(payload["results"]):
        try:
            item = Extraction.model_validate(raw_item)
        except ValidationError as exc:
            logger.info("Skipping malformed result %d: %s", position, exc)
            continue
        index = item.index if item.index is not None else position
        if not 0 <= index < len(leads):
            continue
        answered.add(index)
        result = extraction_to_lead(item, leads[index])
        if isinstance(result, Lead):
            out.leads.append(result)
        else:
            out.rejected.append(result)
    for index, raw in enumerate(leads):
        if index not in answered:
            out.rejected.append(
                Rejection(
                    stage="model",
                    reason="the model returned no result for this item",
                    title=raw.title or truncate(raw.text, 60),
                    source=raw.source,
                    url=raw.url,
                )
            )
    return out


def _describe_profile(profile: Profile) -> str:
    lines = [profile.name]
    if profile.description.strip():
        lines.append(profile.description.strip())
    return "\n".join(lines)


class Extractor(Protocol):
    input_tokens: int
    output_tokens: int
    processed: list[RawLead]
    rejected: list[Rejection]
    failures: list[str]

    async def extract(self, leads: list[RawLead]) -> list[Lead]: ...


class ExtractionAborted(RuntimeError):
    """Raised when the LLM can't be used at all (no key, bad key, unknown model, no server)."""


@dataclass
class Reply:
    text: str = ""
    truncated: bool = False
    refused: bool = False
    error: str | None = None


class LLMExtractor:
    """Shared batching, retry-by-splitting and bookkeeping for both backends.

    ``processed`` lists the raw leads the model actually answered for. Only those
    go into the seen cache, so a failed batch is retried on the next run instead
    of being silently forgotten.
    """

    def __init__(
        self,
        settings: LLMSettings,
        profile: Profile,
        criteria: Criteria | None = None,
        *,
        today: date | None = None,
    ) -> None:
        self.settings = settings
        self.today = today or date.today()
        self.system_prompt = SYSTEM_PROMPT.format(profile=_describe_profile(profile))
        self.input_tokens = 0
        self.output_tokens = 0
        self.processed: list[RawLead] = []
        self.rejected: list[Rejection] = []
        self.failures: list[str] = []

    async def extract(self, leads: list[RawLead]) -> list[Lead]:
        out: list[Lead] = []
        size = self.settings.batch_size
        for start in range(0, len(leads), size):
            batch = leads[start : start + size]
            found = await self._run_batch(batch)
            out.extend(found)
            logger.info(
                "LLM batch %d: %d items -> %d leads", start // size + 1, len(batch), len(found)
            )
        return out

    async def _run_batch(self, batch: list[RawLead]) -> list[Lead]:
        reply = await self._call(self.build_user_message(batch))
        if reply.truncated and len(batch) > 1:
            # Output ran past max_tokens: split the batch and try each half.
            logger.info("Batch of %d hit max_tokens; splitting it", len(batch))
            mid = len(batch) // 2
            return await self._run_batch(batch[:mid]) + await self._run_batch(batch[mid:])
        problem = reply.error
        if problem is None and reply.truncated:
            problem = "the reply hit llm.max_tokens"
        if problem is None and reply.refused:
            problem = "the model declined to answer"
        if problem is None:
            parsed = parse_results(reply.text, batch)
            if parsed.valid:
                self.processed.extend(batch)
                self.rejected.extend(parsed.rejected)
                return parsed.leads
            problem = "the model returned invalid JSON"
        message = (
            f"LLM batch of {len(batch)} item(s) failed: {problem}. They will be retried next run."
        )
        logger.warning(message)
        self.failures.append(message)
        return []

    def build_user_message(self, leads: list[RawLead]) -> str:
        entries = []
        for i, lead in enumerate(leads):
            limit = (
                self.settings.max_chars_per_roundup + 200  # room for the "Part i of n" line
                if lead.roundup
                else self.settings.max_chars_per_lead
            )
            entry: dict[str, Any] = {
                "index": i,
                "source": lead.source,
                "source_url": lead.url,
                "title": lead.title,
                "author": lead.author,
                "published_at": lead.published_at.date().isoformat() if lead.published_at else None,
                "text": truncate(lead.text, limit),
                "extra_urls": lead.extra_urls[: 40 if lead.roundup else 8],
            }
            if lead.roundup:
                entry["roundup"] = True
            entries.append(entry)
        return (
            f"Today is {self.today.isoformat()}. Describe these {len(leads)} items.\n\n"
            + json.dumps(entries, indent=1, ensure_ascii=False)
        )

    async def _call(self, user_message: str) -> Reply:  # pragma: no cover - abstract
        raise NotImplementedError


class ClaudeExtractor(LLMExtractor):
    """Batches raw leads through the Anthropic Messages API."""

    def __init__(
        self,
        settings: LLMSettings,
        profile: Profile,
        criteria: Criteria | None = None,
        *,
        client: Any | None = None,
        today: date | None = None,
    ) -> None:
        super().__init__(settings, profile, criteria, today=today)
        if client is None:
            from anthropic import AsyncAnthropic

            env = settings.key_env or "ANTHROPIC_API_KEY"
            key = os.environ.get(env, "").strip()
            if not key:
                raise ExtractionAborted(
                    f"{env} is not set. Copy .env.example to .env, add your key and run with "
                    "`uv run --env-file .env ...`. Or use a local model (see "
                    "examples/ollama.yaml), or try --collect-only to skip the LLM."
                )
            client = AsyncAnthropic(api_key=key)
        self.client = client

    async def _call(self, user_message: str) -> Reply:
        from anthropic import APIError, AuthenticationError, NotFoundError, PermissionDeniedError

        try:
            response = await self.client.messages.create(
                model=self.settings.model,
                max_tokens=self.settings.max_tokens,
                system=self.system_prompt,
                messages=[{"role": "user", "content": user_message}],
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
            return Reply(error=f"Claude API error: {exc}")

        usage = getattr(response, "usage", None)
        if usage is not None:
            self.input_tokens += usage.input_tokens
            self.output_tokens += usage.output_tokens
        text = next((b.text for b in response.content if b.type == "text"), "")
        return Reply(
            text=text,
            truncated=response.stop_reason == "max_tokens",
            refused=response.stop_reason == "refusal",
        )


class OpenAICompatExtractor(LLMExtractor):
    """Any OpenAI-compatible chat completions API: Ollama, LM Studio, vLLM, OpenAI.

    Uses plain httpx, so it adds no dependency. With Ollama the model runs on
    your own machine and no lead text leaves it.
    """

    def __init__(
        self,
        settings: LLMSettings,
        profile: Profile,
        criteria: Criteria | None = None,
        *,
        today: date | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__(settings, profile, criteria, today=today)
        if not settings.base_url:
            raise ExtractionAborted(
                "llm.base_url is required for provider: openai "
                "(e.g. http://localhost:11434/v1 for Ollama)."
            )
        self.base_url = settings.base_url.rstrip("/")
        self.api_key: str | None = None
        if settings.key_env:
            self.api_key = os.environ.get(settings.key_env, "").strip() or None
            if self.api_key is None:
                raise ExtractionAborted(f"{settings.key_env} is not set (llm.api_key_env).")
        self.transport = transport

    async def _call(self, user_message: str) -> Reply:
        body: dict[str, Any] = {
            "model": self.settings.model,
            "temperature": 0,
            "max_tokens": self.settings.max_tokens,
            "messages": [
                {"role": "system", "content": self.system_prompt},
                {"role": "user", "content": user_message},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "leads", "strict": True, "schema": OUTPUT_SCHEMA},
            },
        }
        if self.settings.reasoning_effort:
            body["reasoning_effort"] = self.settings.reasoning_effort
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        url = f"{self.base_url}/chat/completions"
        try:
            async with httpx.AsyncClient(
                transport=self.transport, timeout=self.settings.timeout_seconds
            ) as client:
                response = await client.post(url, json=body, headers=headers)
        except httpx.ConnectError as exc:
            raise ExtractionAborted(
                f"Could not connect to {self.base_url} ({exc}). Is the server running? "
                "For Ollama: `ollama serve`."
            ) from exc
        except httpx.HTTPError as exc:
            return Reply(error=f"request to {url} failed: {type(exc).__name__}: {exc}")

        if response.status_code in (401, 403):
            raise ExtractionAborted(
                f"{url} rejected the request ({response.status_code}). Check llm.api_key_env."
            )
        if response.status_code == 404:
            raise ExtractionAborted(
                f"{url} returned 404 for model {self.settings.model!r}. Check llm.model "
                f"and llm.base_url (for Ollama: `ollama pull {self.settings.model}`)."
            )
        if response.status_code >= 400:
            return Reply(error=f"HTTP {response.status_code}: {response.text[:200]}")

        data = response.json()
        usage = data.get("usage") or {}
        self.input_tokens += int(usage.get("prompt_tokens") or 0)
        self.output_tokens += int(usage.get("completion_tokens") or 0)
        choice = (data.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        finish = choice.get("finish_reason")
        return Reply(
            text=message.get("content") or "",
            truncated=finish == "length",
            refused=bool(message.get("refusal")) or finish == "content_filter",
        )


def make_extractor(
    settings: LLMSettings, profile: Profile, criteria: Criteria, *, today: date | None = None
) -> LLMExtractor:
    """Build the extractor the config asks for. Raises ExtractionAborted if it can't run."""
    if settings.provider == "openai":
        return OpenAICompatExtractor(settings, profile, criteria, today=today)
    return ClaudeExtractor(settings, profile, criteria, today=today)


class ReplayExtractor:
    """Serves recorded extractions keyed by source URL. Used by the demo and tests.

    A recording is one result, a list of results (a roundup post), or null.
    """

    def __init__(self, recordings: dict[str, Any]) -> None:
        self.recordings = recordings
        self.input_tokens = 0
        self.output_tokens = 0
        self.processed: list[RawLead] = []
        self.rejected: list[Rejection] = []
        self.failures: list[str] = []

    @classmethod
    def from_file(cls, path: Path) -> ReplayExtractor:
        return cls(json.loads(path.read_text(encoding="utf-8")))

    async def extract(self, leads: list[RawLead]) -> list[Lead]:
        out: list[Lead] = []
        for lead in leads:
            recorded = self.recordings.get(lead.url)
            self.processed.append(lead)
            if recorded is None:
                continue
            items = recorded if isinstance(recorded, list) else [recorded]
            for item in items:
                result = extraction_to_lead(Extraction.model_validate(item), lead)
                if isinstance(result, Lead):
                    out.append(result)
                else:
                    self.rejected.append(result)
        return out
