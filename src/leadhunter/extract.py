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
import math
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any, Protocol

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from leadhunter.config import Criteria, LLMSettings, Profile
from leadhunter.duedates import is_sentinel
from leadhunter.models import (
    NOT_NAMED,
    OUTLIER_HOURLY,
    Lead,
    LeadType,
    PayUnit,
    RawLead,
    Rejection,
    RemoteStatus,
)
from leadhunter.text import clean_title, truncate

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
  grant, fellowship, or call for pitches, wherever it is, whoever may apply and whatever
  it pays. False only for things that are not an opening at all (discussion posts, news,
  people seeking work, ads for courses) or that say they are closed or expired.
  Location, remote status, pay and eligibility never make this false. A grant or bid
  announced as a forecast ("Status: forecast (not yet open)") counts: it is an early
  notice the user wants, so set is_opportunity true and add the tag "forecast".
- posting_page_text, when present, is the text of the posting's own web page, read
  because the feed item had almost no text. Use it for the deadline, status, scope and
  organization. A due date before today means the item is closed.
- work_fits: true if the kind of work (the field, the skills, the role) plausibly fits
  what the user is looking for. Answer as if location, remote status, pay and
  employment type did not exist: the tool filters on those itself, using the remote,
  pay and lead_type fields. An onsite reporting job fits a reporter, and a full-time
  Python job that needs relocation fits a Python developer. If the post limits who may
  apply (e.g. nonprofits only) and the user can't, set this false and say so.
- organization: the hiring organization, publication or agency, as named in the post
  or its URL. If it is not named, use "" (never a placeholder like "Unnamed").
- url: the most specific link to this opening, chosen from source_url and extra_urls.
  Prefer a direct posting or application page over a newsletter or landing page.
- pay_text: the pay wording copied exactly from the post, or null if none is given.
- pay_min / pay_max: the numbers in that wording (e.g. 95000 and 120000; 1.5 for
  "$1.50/word"), no math. Fill these in whenever pay_text has a number.
  Use the same number for both when one fixed amount is given. For "up to $X", set
  pay_min to null and pay_max to X; for "from $X" or "$X+", set pay_max to null.
  Null when pay is not stated.
- pay_currency: ISO code such as USD, EUR, GBP; null when pay is not stated.
- pay_unit: what the amount is per: hour, day, week, month, year, word, piece (an
  article, episode, project or other deliverable), or unknown.
- est_words_per_piece: for per-word pay, the piece length (stated, or a typical length
  for that kind of piece). Otherwise null.
- est_hours_per_piece: for per-word or per-piece pay, your estimate of the hours a
  professional would spend on one piece, including reporting. Always fill this in when
  pay_unit is word or piece (e.g. 8 for a 1,200-word reported article). Otherwise null.
- lead_type: fulltime or parttime for a staff job (salary, benefits, 401(k), equity,
  "full-time"); contract or freelance only for a fixed-term or project engagement with
  an outside person or firm that the post itself describes that way; rfp for a request
  for proposals, bids or quotes; grant for funding you apply for.
- remote: remote, hybrid, onsite, or unknown.
- dates use YYYY-MM-DD; use null when unknown.
- match_reason: one short plain sentence on why the work does or does not fit, written
  for the user to read (no "Included:" or "Excluded:" label).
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
# Per-word and per-piece pay needs an hours-per-piece figure. The model's guess is used
# only if it is at least this slow: about 100 finished words per hour of reporting and
# writing, and never less than 4 hours for a piece. Small local models sometimes say a
# 2,000-word feature takes 8 hours, which would turn $1.50/word into $375/hr.
WORDS_PER_HOUR = 100
MIN_HOURS_PER_PIECE = 4.0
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
    amount: float | None = None  # a total (award, contract value, project budget), not a rate


def normalize_pay(item: Extraction) -> Pay:
    """Convert the amounts the model read into USD per hour, in code."""
    text = (item.pay_text or "").strip()
    if item.pay_unit is PayUnit.UNKNOWN and text:
        item = item.model_copy(update={"pay_unit": guess_unit(text)})
    low, high = item.pay_min, item.pay_max
    if low is None and high is None:
        # Small models sometimes copy "$1.50/word" but leave the numbers empty. Read
        # them from the wording here rather than reporting the pay as not stated.
        if not re.search(r"\d", text):
            return Pay()
        amounts = read_amounts(text)
        if amounts is None:
            return Pay(stated=True, text=text, unit=item.pay_unit, basis=UNREAD_PAY)
        update: dict[str, Any] = {"pay_min": amounts[0], "pay_max": amounts[1]}
        if not item.pay_currency and "$" in text:
            update["pay_currency"] = "USD"
        pay = normalize_pay(item.model_copy(update=update))
        pay.basis = f"{pay.basis}; amount read from the pay wording" if pay.basis else None
        return pay
    low = low if low is not None else high
    high = high if high is not None else low
    assert low is not None and high is not None
    low, high = min(low, high), max(low, high)
    pay = Pay(stated=True, text=text or None, unit=item.pay_unit)

    currency = (item.pay_currency or "USD").upper()
    if currency not in ("USD", "US$", "$"):
        pay.basis = f"{currency}; not converted"
        return pay

    unit = item.pay_unit
    if item.lead_type in (LeadType.GRANT, LeadType.RFP) and unit not in HOURS_PER_UNIT:
        # A $150,000 award or contract value is not a rate for one piece of work.
        pay.basis = AWARD_BASIS
        pay.amount = high
        return pay
    if unit is PayUnit.PIECE and _is_project_budget(item, text, high):
        # "$18,000, about 6 weeks" is a budget for a whole project. Dividing it by the
        # 8 hours a default article takes would show $2,250/hr, so without hours from
        # the model or the wording it stays a total, like a contract value.
        pay.amount = high
        hours = item.est_hours_per_piece or _hours_in_text(text)
        if not hours or hours < MIN_HOURS_PER_PIECE:
            pay.basis = PROJECT_BASIS
            return pay
        pay.hourly_min, pay.hourly_max = low / hours, high / hours
        pay.basis = f"project budget / ~{hours:g} h (estimate)"
        pay.estimated = True
        if pay.hourly_max > OUTLIER_HOURLY:
            pay.basis += "; unusually high, check the post"
        return pay
    if unit in HOURS_PER_UNIT:
        hours = HOURS_PER_UNIT[unit]
        pay.hourly_min, pay.hourly_max = low / hours, high / hours
        pay.basis = _BASIS[unit]
    elif unit in (PayUnit.WORD, PayUnit.PIECE):
        words = item.est_words_per_piece or DEFAULT_WORDS_PER_PIECE
        hours, source = _hours_per_piece(item, words)
        if unit is PayUnit.WORD:
            pay.hourly_min, pay.hourly_max = low * words / hours, high * words / hours
            pay.basis = f"per word x ~{words:,.0f} words / ~{hours:g} h ({source})"
        else:
            pay.hourly_min, pay.hourly_max = low / hours, high / hours
            pay.basis = f"per piece / ~{hours:g} h ({source})"
        pay.estimated = True
        if pay.hourly_max is not None and pay.hourly_max > OUTLIER_HOURLY:
            pay.basis += "; unusually high, check the post"
    else:
        pay.basis = "unit unclear; not converted"
    return pay


UNREAD_PAY = "amount not read; check the post"
AWARD_BASIS = "award or contract value; no hourly rate"
PROJECT_BASIS = "project budget; no hourly rate"
# Per-piece pay at or above this, on a contract-style lead, is read as a project budget.
PROJECT_BUDGET_MIN = 2000.0
_PROJECT_WORDS = re.compile(
    r"\bbudget\b|\bproject\b|\bfixed[- ]price\b|\bnot to exceed\b|\btotal\b", re.I
)
_ARTICLE_WORDS = re.compile(r"\b(article|story|essay|episode|feature|pitch|word)s?\b", re.I)
_HOURS = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s?(?:hours|hrs|hr|h)\b", re.I)
_PIECE_WORK_TYPES = (LeadType.CALL_FOR_PITCHES, LeadType.FELLOWSHIP)


def _is_project_budget(item: Extraction, text: str, high: float) -> bool:
    """A per-piece amount that is really the budget for a whole contract or project."""
    if item.lead_type in _PIECE_WORK_TYPES or _ARTICLE_WORDS.search(text):
        return False
    return high >= PROJECT_BUDGET_MIN or bool(_PROJECT_WORDS.search(text))


def _hours_in_text(text: str) -> float | None:
    """'about 180 hours', '~120 h' in the pay wording."""
    match = _HOURS.search(text)
    if not match:
        return None
    try:
        return float(match.group(1).replace(",", ""))
    except ValueError:
        return None


# "$1.50", "US$ 900", "USD 3,000", "$120k". Only dollar amounts are read; other
# currencies are left to the model and reported as not converted.
_AMOUNT = re.compile(r"(?:US\$|USD|\$)\s?(\d[\d,]*(?:\.\d+)?)\s?([kK]\b)?")
_UNIT_WORDS: list[tuple[PayUnit, re.Pattern[str]]] = [
    (PayUnit.WORD, re.compile(r"/\s?word|\b(per|a|each)\s+word\b", re.I)),
    (PayUnit.HOUR, re.compile(r"/\s?(hr|hour|h)\b|\b(per|an|a)\s+hour\b|\bhourly\b", re.I)),
    (PayUnit.DAY, re.compile(r"/\s?day\b|\b(per|a)\s+day\b|\bday rate\b|\bdaily\b", re.I)),
    (PayUnit.WEEK, re.compile(r"/\s?(wk|week)\b|\b(per|a)\s+week\b|\bweekly\b", re.I)),
    (PayUnit.MONTH, re.compile(r"/\s?(mo|month)\b|\b(per|a)\s+month\b|\bmonthly\b", re.I)),
    (
        PayUnit.YEAR,
        re.compile(r"/\s?(yr|year)\b|\b(per|a)\s+year\b|\bannual(ly)?\b|\bsalary\b", re.I),
    ),
    (
        PayUnit.PIECE,
        re.compile(
            r"\b(per|a|each|/)\s?(piece|article|story|essay|episode|post|feature|project)\b"
            r"|\bflat (fee|rate)\b",
            re.I,
        ),
    ),
]


def read_amounts(text: str) -> tuple[float | None, float | None] | None:
    """Dollar amounts in a pay wording: (low, high), with None for an open end."""
    numbers = []
    for match in _AMOUNT.finditer(text):
        try:
            value = float(match.group(1).replace(",", ""))
        except ValueError:
            continue
        numbers.append(value * 1000 if match.group(2) else value)
    if not numbers:
        return None
    low, high = min(numbers[:2]), max(numbers[:2])
    if re.search(r"\bup to\b|\bmax(imum)?\b|\bas much as\b", text, re.I) and len(numbers) == 1:
        return None, high
    if len(numbers) == 1 and re.search(r"\bfrom\b|\bat least\b|\bstarting\b|\+", text, re.I):
        return low, None
    return low, high


def guess_unit(text: str) -> PayUnit:
    """The pay unit named in a pay wording, or UNKNOWN."""
    for unit, pattern in _UNIT_WORDS:
        if pattern.search(text):
            return unit
    return PayUnit.UNKNOWN


def _hours_per_piece(item: Extraction, words: float) -> tuple[float, str]:
    """Hours one piece takes: the model's estimate, but never faster than the floor."""
    knows_length = item.pay_unit is PayUnit.WORD or bool(item.est_words_per_piece)
    if knows_length:
        floor = max(MIN_HOURS_PER_PIECE, round(words / WORDS_PER_HOUR))
        floor_note = f"at least {WORDS_PER_HOUR} words/h"
    else:
        floor = MIN_HOURS_PER_PIECE
        floor_note = f"at least {MIN_HOURS_PER_PIECE:g} h"
    guess = item.est_hours_per_piece
    if not guess or guess <= 0:
        return (floor if knows_length else DEFAULT_HOURS_PER_PIECE), "default estimate"
    if guess < floor:
        return floor, f"estimate raised to {floor_note}"
    return round(guess, 1), "estimate"


# A post that talks about salary or benefits is a staff job, whatever the model called it.
_STAFF_SIGNS = re.compile(
    r"401\(?k\)?|\bfull[- ]time\b|\bbenefits\b|\bequity\b|\bstock options\b|\bpaid time off\b"
    r"|\bhealth (insurance|care|coverage)\b|\bsalary\b",
    re.I,
)
_CONTRACT_SIGNS = re.compile(
    r"\bcontract(s|or|ors|ing)?\b|\bfreelanc\w*|\b1099\b|\bfixed[- ]term\b"
    r"|\bproject[- ]based\b|\bconsult(ant|ing)\b|\bper project\b|\bc2c\b",
    re.I,
)


def correct_lead_type(item: Extraction, raw: RawLead) -> LeadType:
    """Catch staff jobs labeled contract or freelance.

    Small models often call any developer posting "contract". The header (title,
    pay wording, and the post's first line, which on HN hiring threads reads
    "Company | Role | Location | Full-time") decides first: a yearly salary or
    staff wording there makes it full-time unless the header itself says contract
    or freelance. Otherwise the whole body is checked the same way. Body text
    alone can't confirm a contract, because a search for "contractor" returns
    posts that only mention contractors in passing.
    """
    if item.lead_type not in (LeadType.CONTRACT, LeadType.FREELANCE):
        return item.lead_type
    first_line = "" if raw.roundup else raw.text.strip().split("\n", 1)[0]
    header = f"{item.title}\n{item.pay_text or ''}\n{first_line}"
    if _CONTRACT_SIGNS.search(header):
        return item.lead_type
    if item.pay_unit is PayUnit.YEAR or _STAFF_SIGNS.search(header):
        return LeadType.FULLTIME
    if not raw.roundup and _STAFF_SIGNS.search(raw.text) and not _CONTRACT_SIGNS.search(raw.text):
        return LeadType.FULLTIME
    return item.lead_type


def extraction_to_lead(item: Extraction, raw: RawLead) -> Lead | Rejection:
    """Convert a model result into a Lead, or a Rejection saying why it isn't one."""
    first_line = raw.text.strip().split("\n", 1)[0]
    title = clean_title(item.title or raw.title or truncate(first_line, 80)) or "Untitled"
    organization = header_organization(" ".join(item.organization.split()), raw)
    title = drop_org_prefix(title, organization)

    def reject(reason: str) -> Rejection:
        return Rejection(
            stage="model",
            reason=reason,
            title=title,
            organization=organization,
            source=raw.source,
            url=item.url.strip() or raw.url,
        )

    reason = clean_reason(item.match_reason)
    forecast = raw.forecast or bool(_FORECAST.search(raw.text))
    if not item.is_opportunity and forecast and (not reason or _NOT_OPEN_YET.search(reason)):
        # The prompt says forecasts count, but a 9B model still rejects them for not being
        # open yet. Grants.gov marks them in code, so that is trusted over the model.
        item = item.model_copy(update={"is_opportunity": True})
        reason = ""
    if not item.is_opportunity:
        if reason and _ELIGIBILITY.search(reason):
            # Small models put "nonprofits only" under is_opportunity; it is a fit problem.
            return reject(f"you may not be eligible: {reason}")
        if reason and _WRONG_WORK.search(reason):
            # "a commission-only sales role; it does not involve producing videos" is an
            # open posting that doesn't fit, so file it under the heading that says so.
            return reject(f"not the kind of work you described: {reason}")
        return reject(f"not an open opportunity: {reason or 'no reason given'}")
    if not item.work_fits and not objects_only_to_logistics(reason):
        if reason and _ELIGIBILITY.search(reason):
            return reject(f"you may not be eligible: {reason}")
        return reject(f"not the kind of work you described: {reason}".rstrip(": "))
    if _PLACEHOLDER_ORG.search(organization):
        # Thin feeds (title and city only) often don't name the employer. The posting
        # link still works, so keep the lead and say so rather than inventing a name.
        organization = ""
    pay = normalize_pay(item)
    lead_type = correct_lead_type(item, raw)
    notes = [reason] if reason else []
    if lead_type is not item.lead_type:
        notes.append(f"Listed as {lead_type.label}: the post describes a staff job.")
    tags = [t.strip().lower() for t in item.tags if t.strip()]
    if forecast:
        notes.append("Forecast: announced, not open for applications yet.")
        tags = ["forecast", *[t for t in tags if t != "forecast"]]
    confidence = max(0.0, min(1.0, item.confidence))
    if raw.thin and not raw.page_text:
        # The model saw a title and nothing else; its confidence means little.
        confidence = min(confidence, TITLE_ONLY_CONFIDENCE)
        notes.append(
            "Judged from the title only: the feed had no description and the "
            "posting page couldn't be read. Open the posting to check dates."
        )
    elif raw.page_text:
        notes.append("Details read from the posting page.")
    match_reason = " ".join(notes) or None
    # A due date the source gives as a field beats anything read from prose. A model
    # date far in the future is a placeholder ("01/01/2099"), not a deadline.
    model_deadline = _parse_date(item.deadline)
    if is_sentinel(model_deadline) or raw.open_ended:
        model_deadline = None
    deadline = raw.due_date or model_deadline
    deadline_from_source = raw.due_date is not None
    deadline_from_page = deadline is None and raw.page_deadline is not None
    deadline = deadline or raw.page_deadline
    if raw.open_ended:
        notes.append("Open-ended: the source gives no fixed close date.")
        match_reason = " ".join(notes) or None
    return Lead(
        title=title,
        organization=organization or NOT_NAMED,
        lead_type=lead_type,
        summary=item.summary.strip(),
        url=_absolute(item.url) or raw.url,
        apply_url=_absolute(item.apply_url),
        pay_text=pay.text,
        pay_unit=pay.unit,
        pay_hourly_min=_round(pay.hourly_min),
        pay_hourly_max=_round(pay.hourly_max),
        pay_estimated=pay.estimated,
        pay_basis=pay.basis,
        pay_amount=pay.amount,
        pay_stated=pay.stated,
        remote=item.remote,
        location=item.location,
        deadline=deadline,
        deadline_from_page=deadline_from_page,
        deadline_from_source=deadline_from_source,
        posted_on=_parse_date(item.posted_on)
        or (raw.published_at.date() if raw.published_at else None),
        tags=tags,
        match_reason=match_reason,
        confidence=confidence,
        source=raw.source,
        source_type=raw.source_type,
        raw_fingerprint=raw.fingerprint,
    )


TITLE_ONLY_CONFIDENCE = 0.6
_FORECAST = re.compile(r"^Status: forecast\b", re.I | re.M)
_NOT_OPEN_YET = re.compile(
    r"forecast|not (yet|currently) (open|accepting)|not open yet|applications? (are )?not"
    r"|not been posted|future",
    re.I,
)
# An is_opportunity=false reason that is really about the kind of work.
_WRONG_WORK = re.compile(
    r"(does not|doesn't|do not|don't) (involve|require|include) |\bnot the kind of\b"
    r"|\bunrelated to\b|\bnot related to\b|outside (the|your) (field|scope|skills)",
    re.I,
)
_REASON_LABEL = re.compile(r"^\s*(included|excluded|include|exclude|reason|match)\s*[:\-]\s*", re.I)
_ELIGIBILITY = re.compile(
    r"eligib|restricted to|\bonly (open )?(to|for)\b|limited to|reserved for"
    r"|non-?profits? only|ngos? only|\bmust be an?\b",
    re.I,
)
# A rejection that only talks about these is about logistics the criteria handle in code.
_LOGISTICS = re.compile(
    r"full[- ]time|part[- ]time|staff (role|job|position)|permanent|on-?site|in[- ]office"
    r"|hybrid|relocat|\bremote\b|located in|based in|\bvisa\b|time ?zone|salary|\bpay\b",
    re.I,
)
_SKILLS_FIT = re.compile(
    r"(?<!not )(?<!n't )(?<!not a )\b(fits|matches|aligns with|relevant to|suits"
    r"|good fit|strong fit|skills? (fit|match))\b",
    re.I,
)


# HN hiring posts separate fields with "|", but some use a spaced hyphen or dash.
_HEADER_SEP = re.compile(r"\s*\|\s*|\s+[-\u2013\u2014]\s+")


def _squash(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def header_fields(line: str) -> list[str]:
    """'Acme - Remote (US) - Contract' -> ['Acme', 'Remote (US)', 'Contract']."""
    return [part for part in _HEADER_SEP.split(line.strip()) if part]


def drop_org_prefix(title: str, organization: str) -> str:
    """'Acme | Senior Engineer | Remote' -> 'Senior Engineer | Remote' when Acme is the org."""
    match = _HEADER_SEP.search(title)
    if not match or not organization:
        return title
    head, rest = title[: match.start()], title[match.end() :]
    if rest.strip() and _squash(_strip_brackets(head)) == _squash(organization):
        return rest.strip()
    return title


def _strip_brackets(text: str) -> str:
    return re.sub(r"\s*[\[(][^\])]*[\])]", "", text).strip()


def header_organization(organization: str, raw: RawLead) -> str:
    """For HN posts, trust the company named at the start of the header over a guess.

    Small models sometimes build an organization from a contact handle
    ("Director of Coders" from t.me/directorcoder). If the name they give isn't
    in the post at all, and the header starts with a short name, use that.
    """
    if raw.source_type != "hackernews" or not organization:
        return organization
    # Links don't count: "directorofcoders.business" is where the guess came from.
    prose = re.sub(
        r"\S*(https?://|www\.|\.[a-z]{2,}/)\S*|\S+\.(com|net|org|io|business|dev)\b", " ", raw.text
    )
    if _squash(organization) in _squash(prose):
        return organization
    fields = header_fields(raw.text.strip().split("\n", 1)[0])
    if len(fields) < 2:
        return organization
    head = _strip_brackets(fields[0])
    if 1 < len(head) <= 40 and len(head.split()) <= 5:
        return head
    return organization


def clean_reason(reason: str | None) -> str:
    """The model's reason as a plain sentence for the workbook: no prompt-style labels."""
    text = " ".join((reason or "").split())
    while (match := _REASON_LABEL.match(text)) is not None:
        text = text[match.end() :]
    return text[:1].upper() + text[1:] if text else ""


_KIND_MISMATCH = re.compile(
    r"\bskills?\b|\bfield\b|unrelated|not related|different (kind|type|field|area)"
    r"|outside (the|your|this)|(does not|doesn't) match the|\bnot (a|an) [\w-]+ (role|job|position)"
    r"|\binstead of\b|\bnot (journalism|writing|editorial|development|engineering|software)\b",
    re.I,
)


# "...which does not fit the user's need for engineering work": a verdict on the work.
_DOES_NOT_FIT = re.compile(
    r"\b(does not|doesn't|do not|don't|is not|isn't) (fit|match|align|suit)|\bunrelated\b", re.I
)


def objects_only_to_logistics(reason: str) -> bool:
    """True when the model rejected only on job type, location or pay.

    The prompt says to ignore those, and the criteria apply them in code, but a 9B
    model still writes "Fits Python skills but is a full-time role in Belgium" or
    "requires onsite work, which may not fit remote preferences". Such leads go on
    to the criteria, which drop them under the right heading if they should go.
    """
    if not _LOGISTICS.search(reason) or _DOES_NOT_FIT.search(reason):
        return False
    return bool(_SKILLS_FIT.search(reason)) or not _KIND_MISMATCH.search(reason)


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


def parse_results(
    text: str, leads: list[RawLead], recorder: dict[str, list[Any]] | None = None
) -> Parsed:
    """Parse the model's JSON. ``valid`` is False when the reply wasn't usable at all.

    With ``recorder``, each usable answer is also stored under its item's URL (an
    empty list for an item the model said nothing about), in the format
    ``ReplayExtractor`` reads. That is how a real run is saved for offline replay.
    """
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
        if recorder is not None:
            recorder.setdefault(leads[index].url, []).append(
                item.model_dump(mode="json", exclude={"index"}, exclude_none=True)
            )
        result = extraction_to_lead(item, leads[index])
        if isinstance(result, Lead):
            out.leads.append(result)
        else:
            out.rejected.append(result)
    for index, raw in enumerate(leads):
        if index not in answered:
            if recorder is not None:
                recorder.setdefault(raw.url, [])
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
        # Called with (batch number, total batches) before each batch is sent.
        self.on_batch: Callable[[int, int], None] | None = None
        # When set, every answer is stored here by item URL (see parse_results).
        self.recorder: dict[str, list[Any]] | None = None

    async def extract(self, leads: list[RawLead]) -> list[Lead]:
        out: list[Lead] = []
        size = self.settings.batch_size
        total = math.ceil(len(leads) / size)
        for number, start in enumerate(range(0, len(leads), size), 1):
            batch = leads[start : start + size]
            if self.on_batch is not None:
                self.on_batch(number, total)
            found = await self._run_batch(batch)
            out.extend(found)
            logger.info(
                "LLM batch %d/%d: %d items -> %d leads", number, total, len(batch), len(found)
            )
        return out

    async def _run_batch(self, batch: list[RawLead], *, retried: bool = False) -> list[Lead]:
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
            parsed = parse_results(reply.text, batch, self.recorder)
            if parsed.valid:
                self.processed.extend(batch)
                self.rejected.extend(parsed.rejected)
                return parsed.leads
            if not retried:
                # Small local models occasionally emit broken JSON; one retry usually fixes it.
                logger.info("Batch of %d returned invalid JSON; retrying once", len(batch))
                return await self._run_batch(batch, retried=True)
            problem = "the model returned invalid JSON twice"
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
            if lead.page_text:
                entry["posting_page_text"] = truncate(
                    lead.page_text, self.settings.max_chars_per_lead
                )
            entries.append(entry)
        return (
            f"Today is {self.today.isoformat()}. Describe these {len(leads)} items.\n\n"
            + json.dumps(entries, indent=1, ensure_ascii=False)
        )

    async def preflight(self) -> None:
        """Cheap check that the model can be reached, run before any source is fetched."""

    async def _call(self, user_message: str) -> Reply:  # pragma: no cover - abstract
        raise NotImplementedError


NO_CREDENTIALS = (
    "Set ANTHROPIC_API_KEY or run 'ant auth login'. To avoid Claude, add "
    "`--ollama qwen3.5:9b` (see examples/ollama.yaml) or `--collect-only`."
)


def _is_expired_login(exc: BaseException) -> bool:
    """The SDK's failure to refresh an 'ant auth login' session (an AnthropicError, not an
    APIError). Its class lives in a private module, so import it defensively and fall back to
    matching the class name if that path moves."""
    try:
        from anthropic.lib.credentials._workload import WorkloadIdentityError

        if isinstance(exc, WorkloadIdentityError):
            return True
    except ImportError:
        pass
    return any(c.__name__ == "WorkloadIdentityError" for c in type(exc).__mro__)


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
            from anthropic import AnthropicError, AsyncAnthropic, CredentialsError

            # The SDK's own credential chain decides (ANTHROPIC_API_KEY, or a login made
            # with `ant auth login`). Only an env var the user named in llm.api_key_env
            # is read here.
            env = settings.key_env
            if env:
                key = os.environ.get(env, "").strip()
                if not key:
                    raise ExtractionAborted(f"{env} is not set (llm.api_key_env). {NO_CREDENTIALS}")
                client = AsyncAnthropic(api_key=key)
            else:
                try:
                    client = AsyncAnthropic()
                except AnthropicError as exc:  # a configured login that can't be used
                    if not (isinstance(exc, CredentialsError) or _is_expired_login(exc)):
                        raise
                    raise ExtractionAborted(
                        f"Claude credentials could not be used. {NO_CREDENTIALS}"
                    ) from exc
        self.client = client
        self.cache_read_tokens = 0
        self.cache_write_tokens = 0
        # One entry per API call: the response's usage, kept so a run's cost can be worked out.
        self.usage_log: list[dict[str, int]] = []

    async def preflight(self) -> None:
        """Count tokens for a one-word message (free) so missing credentials or a wrong
        model name stop the run before any source is fetched."""
        from anthropic import AnthropicError

        try:
            await self.client.messages.count_tokens(
                model=self.settings.model, messages=[{"role": "user", "content": "hi"}]
            )
        except (AnthropicError, TypeError) as exc:
            self._raise_if_fatal(exc)  # anything else is left for the real call to report

    def _raise_if_fatal(self, exc: Exception) -> None:
        from anthropic import (
            AuthenticationError,
            CredentialsError,
            NotFoundError,
            PermissionDeniedError,
        )

        if _is_expired_login(exc):
            raise ExtractionAborted(
                "Claude sign-in could not be refreshed (your sign-in may have expired). "
                f"{NO_CREDENTIALS}"
            ) from exc
        if isinstance(exc, CredentialsError):
            # A configured login (profile) that is missing or unreadable.
            raise ExtractionAborted(
                f"Claude credentials could not be used. {NO_CREDENTIALS}"
            ) from exc
        if isinstance(exc, TypeError):
            # The SDK raises TypeError("Could not resolve authentication method ...")
            # when no API key, token or login is found.
            if "authentication" in str(exc):
                raise ExtractionAborted(f"No Claude credentials found. {NO_CREDENTIALS}") from exc
            raise exc
        if isinstance(exc, AuthenticationError | PermissionDeniedError):
            raise ExtractionAborted(
                f"Claude API rejected the request ({exc.status_code}). {NO_CREDENTIALS}"
            ) from exc
        if isinstance(exc, NotFoundError):
            raise ExtractionAborted(
                f"Claude API returned 404 for model {self.settings.model!r}. "
                "Check llm.model in your config."
            ) from exc

    async def _call(self, user_message: str) -> Reply:
        from anthropic import AnthropicError, APIError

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
        except APIError as exc:
            self._raise_if_fatal(exc)
            return Reply(error=f"Claude API error: {exc}")
        except (AnthropicError, TypeError) as exc:  # no/unusable credentials, expired login
            self._raise_if_fatal(exc)
            raise

        usage = getattr(response, "usage", None)
        if usage is not None:
            entry = {
                "input_tokens": usage.input_tokens or 0,
                "output_tokens": usage.output_tokens or 0,
                "cache_read_input_tokens": getattr(usage, "cache_read_input_tokens", 0) or 0,
                "cache_creation_input_tokens": getattr(usage, "cache_creation_input_tokens", 0)
                or 0,
            }
            self.usage_log.append(entry)
            self.input_tokens += entry["input_tokens"]
            self.output_tokens += entry["output_tokens"]
            self.cache_read_tokens += entry["cache_read_input_tokens"]
            self.cache_write_tokens += entry["cache_creation_input_tokens"]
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

    async def preflight(self) -> None:
        """Ask the server which models it has, so a typo fails before collection, not after.

        Servers that don't list models (or answer oddly) are given the benefit of
        the doubt: the first real request reports any problem.
        """
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        try:
            async with httpx.AsyncClient(transport=self.transport, timeout=10) as client:
                response = await client.get(f"{self.base_url}/models", headers=headers)
        except httpx.ConnectError as exc:
            raise ExtractionAborted(
                f"Could not connect to {self.base_url} ({exc}). Is the server running? "
                "For Ollama: `ollama serve`."
            ) from exc
        except httpx.HTTPError:
            return
        if response.status_code in (401, 403):
            raise ExtractionAborted(
                f"{self.base_url}/models rejected the request ({response.status_code}). "
                "Check llm.api_key_env."
            )
        if response.status_code != 200:
            return
        try:
            ids = {str(m.get("id")) for m in response.json().get("data", [])}
        except (ValueError, AttributeError):
            return
        model = self.settings.model
        if ids and model not in ids and f"{model}:latest" not in ids:
            hint = f" For Ollama: `ollama pull {model}`." if ":11434" in self.base_url else ""
            shown = sorted(ids)
            available = ", ".join(shown[:8])
            if len(shown) > 8:
                more = "`ollama list`" if ":11434" in self.base_url else f"{self.base_url}/models"
                available += f" and {len(shown) - 8} more; see {more}"
            raise ExtractionAborted(
                f"{self.base_url} has no model {model!r} (it has: {available}).{hint}"
            )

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
        effort = self.settings.reasoning_effort
        if effort is None and ":11434" in self.base_url:
            # Ollama's port. Thinking models (qwen3.5 and friends) spend minutes reasoning
            # before answering unless told not to; extraction doesn't need it.
            effort = "none"
        if effort and effort != "default":
            body["reasoning_effort"] = effort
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
            if recorded == []:
                # A recorded real run where the model returned nothing for this item.
                self.rejected.append(
                    Rejection(
                        stage="model",
                        reason="the model returned no result for this item",
                        title=lead.title or truncate(lead.text, 60),
                        source=lead.source,
                        url=lead.url,
                    )
                )
                continue
            items = recorded if isinstance(recorded, list) else [recorded]
            for item in items:
                result = extraction_to_lead(Extraction.model_validate(item), lead)
                if isinstance(result, Lead):
                    out.append(result)
                else:
                    self.rejected.append(result)
        return out
