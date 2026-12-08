"""YAML configuration: what to look for, where to look, and how to filter."""

from __future__ import annotations

import difflib
import re
from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from leadhunter.models import LeadType

DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_USER_AGENT = "lead-hunter/0.1 (polite RSS and API reader)"


class ConfigError(ValueError):
    """A config file that can't be loaded, with a message meant for people, not tracebacks."""


class _Strict(BaseModel):
    # A typo such as `min_hourly_rte` must fail loudly instead of silently doing nothing.
    model_config = ConfigDict(extra="forbid")


class Profile(_Strict):
    name: str = "Lead search"
    description: str = Field(
        default="",
        description="Plain-language description of what you want. Sent to the LLM verbatim.",
    )


class Criteria(_Strict):
    lookback_days: int = Field(default=14, ge=1)
    include_keywords: list[str] = Field(
        default_factory=list,
        description="Cheap pre-filter before the LLM: a lead must contain at least one of these.",
    )
    exclude_keywords: list[str] = Field(default_factory=list)
    min_hourly_rate: float | None = Field(
        default=None,
        ge=0,
        description="Minimum USD/hour. Salaries convert in code; per-piece rates are estimates.",
    )
    include_unknown_pay: bool = True
    remote_only: bool = False
    lead_types: list[LeadType] = Field(default_factory=lambda: list(LeadType))
    min_confidence: float = Field(default=0.6, ge=0.0, le=1.0)
    drop_past_deadlines: bool = Field(
        default=True,
        description="Drop leads whose deadline is before the day of the run. A due date "
        "given by the source itself (SAM.gov, NYC, LA, Grants.gov) is checked before the "
        "model is called; one the model reads is checked after.",
    )
    max_forecast_age_days: int = Field(
        default=365,
        ge=1,
        description="A grant forecast announced longer ago than this, with no close date, "
        "is treated as stale and dropped before the model.",
    )


class LLMSettings(_Strict):
    provider: Literal["anthropic", "openai"] = Field(
        default="anthropic",
        description="anthropic (Claude) or openai (any OpenAI-compatible API, e.g. Ollama).",
    )
    model: str = DEFAULT_MODEL
    base_url: str | None = Field(
        default=None,
        description="For provider: openai. e.g. http://localhost:11434/v1 for Ollama.",
    )
    api_key_env: str | None = Field(
        default=None,
        description="Environment variable holding the API key. Defaults to ANTHROPIC_API_KEY "
        "for anthropic; for openai no key is sent unless this is set.",
    )
    reasoning_effort: str | None = Field(
        default=None,
        description="Passed through to OpenAI-compatible APIs. 'none' turns off thinking "
        "on local reasoning models, which is much faster for extraction. Defaults to 'none' "
        "when base_url is an Ollama server (port 11434); set 'default' to send nothing.",
    )
    # Output runs to roughly 350 tokens per lead, so 20 leads stays well under max_tokens.
    batch_size: int = Field(default=10, ge=1, le=20)
    max_chars_per_lead: int = Field(default=4000, ge=200)
    max_chars_per_roundup: int = Field(
        default=6000,
        ge=1000,
        description="Roundup posts longer than this are split into parts of this size.",
    )
    max_items_per_run: int | None = Field(
        default=200,
        ge=1,
        description="Send at most this many new items to the model in one run (newest "
        "first); the rest wait for the next run. Caps time and token spend. null = no cap.",
    )
    read_thin_posts: bool = Field(
        default=True,
        description="When a feed item has almost no text (many city bid feeds carry only a "
        "title), read its posting page and give that to the model, so due dates and status "
        "on the page are seen. One extra polite request per such item.",
    )
    max_tokens: int = Field(default=8000, ge=512)
    timeout_seconds: float = Field(default=300.0, gt=0)

    @property
    def key_env(self) -> str | None:
        if self.api_key_env:
            return self.api_key_env
        return "ANTHROPIC_API_KEY" if self.provider == "anthropic" else None

    @property
    def label(self) -> str:
        if self.provider == "openai":
            host = urlsplit(self.base_url or "").netloc or "OpenAI-compatible API"
            return f"{self.model} via {host}"
        return self.model


class HttpSettings(_Strict):
    user_agent: str = DEFAULT_USER_AGENT
    min_delay_seconds: float = Field(
        default=2.0, ge=0.0, description="Minimum gap between requests to the same host."
    )
    timeout_seconds: float = Field(default=20.0, gt=0)
    max_retries: int = Field(default=2, ge=0, le=5)


class ValidationSettings(_Strict):
    enabled: bool = True
    generic_paths: list[str] = Field(
        default_factory=lambda: [
            "/careers",
            "/jobs",
            "/about/jobs",
            "/work-with-us",
            "/join-us",
            "/opportunities",
        ],
        description="If a link ends up on one of these paths it is a landing page, not a lead.",
    )


class OutputSettings(_Strict):
    path: str = Field(
        default="output/leads-{date}.xlsx",
        description="{date} and {time} are filled in. An existing file is never overwritten: "
        "a second run on the same day writes leads-<date>-2.xlsx.",
    )
    include_filtered_out: bool = Field(
        default=True, description="Add a 'Filtered out' sheet listing what was dropped and why."
    )

    def resolve(self, now: date | datetime, base: Path | None = None) -> Path:
        today = now.date() if isinstance(now, datetime) else now
        clock = now.strftime("%H%M") if isinstance(now, datetime) else "0000"
        path = Path(self.path.replace("{date}", today.isoformat()).replace("{time}", clock))
        if base is not None and not path.is_absolute():
            path = base / path
        return path


class StateSettings(_Strict):
    path: str | None = ".lead-hunter/state.sqlite3"


# --- Sources -----------------------------------------------------------------


class _SourceBase(_Strict):
    name: str | None = None
    enabled: bool = True
    keywords: list[str] = Field(
        default_factory=list,
        description="Keep only items from this source whose title or text mentions one of "
        "these (whole words, any case). Checked in code before the model; useful on broad "
        "bid lists. Dropped items are listed on the Filtered out sheet.",
    )


class _FeedOptions(_SourceBase):
    limit: int | None = Field(
        default=100, ge=1, description="Keep only the newest N items from this feed."
    )
    roundup: bool = Field(
        default=False,
        description="Posts list many opportunities (newsletter roundups). The model returns "
        "one lead per opportunity; long posts are split into llm.max_chars_per_roundup parts.",
    )


class RSSSource(_FeedOptions):
    type: Literal["rss"]
    url: str

    @field_validator("url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        value = value.strip()
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ValueError(f"expected a full http(s) URL, got {value!r}")
        return value

    @property
    def display_name(self) -> str:
        return self.name or self.url


class SubstackSource(_FeedOptions):
    """Shorthand for a Substack publication's public RSS feed."""

    type: Literal["substack"]
    publication: str

    @field_validator("publication")
    @classmethod
    def _bare_name(cls, value: str) -> str:
        """Accept 'name', 'name.substack.com' or 'https://name.substack.com/'."""
        value = value.strip()
        if "://" in value:
            value = urlsplit(value).netloc
        value = value.strip("/").removesuffix(".substack.com")
        if not value or "/" in value or "." in value:
            raise ValueError(
                f"expected a Substack publication name like 'journojobs', got {value!r}. "
                "For a custom domain, use an rss source with its /feed URL."
            )
        return value

    @property
    def url(self) -> str:
        return f"https://{self.publication}.substack.com/feed"

    @property
    def display_name(self) -> str:
        return self.name or f"Substack: {self.publication}"


class MastodonSource(_SourceBase):
    """Public hashtag timeline on a Mastodon instance (no account needed)."""

    type: Literal["mastodon"]
    instance: str
    hashtag: str
    limit: int = Field(default=40, ge=1, le=40)

    @field_validator("hashtag")
    @classmethod
    def _strip_hash(cls, value: str) -> str:
        return value.lstrip("#")

    @field_validator("instance")
    @classmethod
    def _bare_host(cls, value: str) -> str:
        value = value.strip()
        return (urlsplit(value).netloc if "://" in value else value).strip("/")

    @property
    def display_name(self) -> str:
        return self.name or f"Mastodon {self.instance} #{self.hashtag}"


class HackerNewsSource(_SourceBase):
    """Hacker News comments via the public Algolia search API."""

    type: Literal["hackernews"]
    query: str = ""
    story_id: int | None = Field(
        default=None, description="Limit to one thread, e.g. a monthly 'Who is hiring?' post."
    )
    thread: Literal["who_is_hiring"] | None = Field(
        default=None,
        description="Look up this month's 'Ask HN: Who is hiring?' thread automatically.",
    )
    skip_job_seekers: bool = Field(
        default=True,
        description="Ignore comments in 'Who wants to be hired?' threads (people seeking work).",
    )
    limit: int = Field(default=50, ge=1, le=200)

    @property
    def display_name(self) -> str:
        if self.name:
            return self.name
        if self.story_id:
            return f"Hacker News thread {self.story_id}"
        if self.thread:
            return "Hacker News: Who is hiring?" + (f" ({self.query})" if self.query else "")
        return f"Hacker News: {self.query}"


# Grants.gov funding categories and applicant types, by a readable name.
GRANT_CATEGORIES = {
    "agriculture": "AG",
    "arts": "AR",
    "business_and_commerce": "BC",
    "community_development": "CD",
    "education": "ED",
    "employment_and_training": "ELT",
    "energy": "EN",
    "environment": "ENV",
    "health": "HL",
    "housing": "HO",
    "humanities": "HU",
    "information_and_statistics": "IS",
    "natural_resources": "NR",
    "regional_development": "RD",
    "science_and_technology": "ST",
    "transportation": "T",
    "other": "O",
}
GRANT_ELIGIBILITY = {
    "small_business": "23",
    "for_profit": "22",
    "nonprofit": "12|13",
    "unrestricted": "99",
    "state_government": "00",
    "county_government": "01",
    "city_or_township": "02",
    "tribal_government": "07",
    "other": "25",
}


def suggest(value: str, choices: Iterable[str]) -> str | None:
    """The closest choice to a mistyped value: a prefix match first, then a near spelling."""
    key = value.strip().lower()
    options = list(choices)
    if len(key) >= 3:
        starts = [c for c in options if c.lower().startswith(key) or key.startswith(c.lower())]
        if len(starts) == 1:
            return starts[0]
    guess = difflib.get_close_matches(key, options, n=1, cutoff=0.6)
    return guess[0] if guess else None


def _pick(value: list[str], names: dict[str, str], what: str) -> list[str]:
    out = []
    for raw in value:
        key = raw.strip().lower().replace(" ", "_").replace("-", "_")
        if key not in names:
            guess = suggest(key, names)
            hint = f" Did you mean '{guess}'?" if guess else ""
            raise ValueError(f"unknown {what} '{raw}'.{hint} Use any of: {', '.join(names)}")
        out.append(key)
    return out


class GrantsGovSource(_SourceBase):
    """Open and forecast federal funding opportunities from the public Grants.gov API."""

    type: Literal["grantsgov"]
    keyword: str = ""
    categories: list[str] = Field(
        default_factory=list, description="Funding categories, e.g. business_and_commerce."
    )
    eligibility: list[str] = Field(
        default_factory=list, description="Who may apply, e.g. small_business, nonprofit."
    )
    agencies: list[str] = Field(
        default_factory=list, description="Grants.gov agency codes, e.g. DOC-EDA, SBA."
    )
    include_forecasts: bool = Field(
        default=True, description="Also return opportunities announced but not yet open."
    )
    details: bool = Field(
        default=True,
        description="Fetch each opportunity's synopsis, award range and eligibility "
        "(one extra request each). Without it the model sees only the title and dates.",
    )
    limit: int = Field(default=25, ge=1, le=100)

    @field_validator("categories")
    @classmethod
    def _check_categories(cls, value: list[str]) -> list[str]:
        return _pick(value, GRANT_CATEGORIES, "category")

    @field_validator("eligibility")
    @classmethod
    def _check_eligibility(cls, value: list[str]) -> list[str]:
        return _pick(value, GRANT_ELIGIBILITY, "eligibility")

    @property
    def display_name(self) -> str:
        return self.name or "Grants.gov" + (f": {self.keyword}" if self.keyword else "")


SAMGOV_EXTRACT_URL = (
    "https://s3.amazonaws.com/falextracts/Contract%20Opportunities/datagov/"
    "ContractOpportunitiesFullCSV.csv"
)
# SAM.gov notice types worth a bid: the extract also lists awards and justifications.
SAMGOV_NOTICE_TYPES = {
    "solicitation": "Solicitation",
    "combined_synopsis": "Combined Synopsis/Solicitation",
    "presolicitation": "Presolicitation",
    "sources_sought": "Sources Sought",
    "special_notice": "Special Notice",
}
US_STATES = frozenset({
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "DC", "FL", "GA", "HI", "ID", "IL", "IN",
    "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH",
    "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT",
    "VT", "VA", "WA", "WV", "WI", "WY", "PR", "GU", "VI", "AS", "MP",
})  # fmt: skip


class SamGovSource(_SourceBase):
    """Federal contract opportunities from SAM.gov's public CSV extract (no key needed).

    SAM.gov publishes every open notice as one CSV file (about 230 MB), refreshed
    daily. Its terms allow downloading the extract and forbid scraping the site, so
    this reads the file: downloaded at most once per ``max_age_hours`` into
    ``cache_dir``, or read from ``file`` if you download it yourself.
    """

    type: Literal["samgov"]
    naics: list[str] = Field(
        default_factory=list,
        description="NAICS industry codes to keep, e.g. 561730 (landscaping). A code with "
        "fewer than 6 digits matches every code that starts with it (2389 = site prep).",
    )
    states: list[str] = Field(
        default_factory=list,
        description="Two-letter place-of-performance states, e.g. [CA]. Notices that name no "
        "state are kept only if include_no_state is true.",
    )
    include_no_state: bool = Field(
        default=False,
        description="Keep notices with no place-of-performance state when states is set.",
    )
    notice_types: list[str] = Field(
        default_factory=lambda: ["solicitation", "combined_synopsis", "presolicitation"],
        description="Any of: " + ", ".join(SAMGOV_NOTICE_TYPES),
    )
    set_aside_only: bool = Field(
        default=False, description="Keep only notices set aside for small businesses."
    )
    url: str = SAMGOV_EXTRACT_URL
    file: str | None = Field(
        default=None, description="Read this local copy of the extract instead of downloading."
    )
    cache_dir: str = ".lead-hunter/cache"
    max_age_hours: float = Field(default=20.0, ge=0)
    limit: int = Field(default=300, ge=1)

    @field_validator("naics")
    @classmethod
    def _check_naics(cls, value: list[str]) -> list[str]:
        out = []
        for code in value:
            code = str(code).strip()
            if not re.fullmatch(r"\d{2,6}", code):
                raise ValueError(f"NAICS codes are 2 to 6 digits, got {code!r}")
            out.append(code)
        return out

    @field_validator("states")
    @classmethod
    def _check_states(cls, value: list[str]) -> list[str]:
        out = [s.strip().upper() for s in value]
        bad = [s for s in out if s not in US_STATES]
        if bad:
            raise ValueError(f"unknown state code(s) {bad}; use two-letter codes like CA, NY")
        return out

    @field_validator("notice_types")
    @classmethod
    def _check_types(cls, value: list[str]) -> list[str]:
        return _pick(value, SAMGOV_NOTICE_TYPES, "notice type")

    @property
    def display_name(self) -> str:
        return self.name or "SAM.gov contract opportunities"


class NYCCityRecordSource(_SourceBase):
    """New York City solicitations from the City Record Online open dataset (dg92-zbpx)."""

    type: Literal["nyc_city_record"]
    categories: list[str] = Field(
        default_factory=list,
        description="Keep these City Record categories, e.g. 'Construction/Construction "
        "Services', 'Construction Related Services', 'Goods', 'Services (other than human "
        "services)'. Empty keeps all.",
    )
    agencies: list[str] = Field(
        default_factory=list, description="Keep these agencies (substring match, any case)."
    )
    limit: int = Field(default=500, ge=1, le=5000)

    @property
    def display_name(self) -> str:
        return self.name or "NYC City Record solicitations"


class LARampSource(_SourceBase):
    """Open bids in the Los Angeles region from the LA RAMP open dataset (hf3r-utnq)."""

    type: Literal["la_ramp"]
    categories: list[str] = Field(
        default_factory=list,
        description="Keep these RAMP categories: Construction, Personal Services, Commodity. "
        "Empty keeps all.",
    )
    departments: list[str] = Field(
        default_factory=list,
        description="Keep these departments (substring match), e.g. 'Los Angeles County', "
        "'Water & Power', 'Port of Long Beach'. Empty keeps all.",
    )
    apply_lookback: bool = Field(
        default=False,
        description="RAMP lists only bids that are still open, so by default every one is "
        "read however long ago it was posted (the seen cache skips repeats on later runs). "
        "Set true to apply criteria.lookback_days to the posting date as well.",
    )
    limit: int = Field(default=1000, ge=1, le=5000)

    @property
    def display_name(self) -> str:
        return self.name or "LA RAMP open bids"


SourceConfig = Annotated[
    RSSSource
    | SubstackSource
    | MastodonSource
    | HackerNewsSource
    | GrantsGovSource
    | SamGovSource
    | NYCCityRecordSource
    | LARampSource,
    Field(discriminator="type"),
]


class AppConfig(_Strict):
    profile: Profile = Field(default_factory=Profile)
    criteria: Criteria = Field(default_factory=Criteria)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    http: HttpSettings = Field(default_factory=HttpSettings)
    validation: ValidationSettings = Field(default_factory=ValidationSettings)
    output: OutputSettings = Field(default_factory=OutputSettings)
    state: StateSettings = Field(default_factory=StateSettings)
    sources: list[SourceConfig] = Field(default_factory=list)

    @property
    def enabled_sources(self) -> list[SourceConfig]:
        return [s for s in self.sources if s.enabled]


SOURCE_TYPES = (
    "rss",
    "substack",
    "mastodon",
    "hackernews",
    "grantsgov",
    "samgov",
    "nyc_city_record",
    "la_ramp",
)


def load_config(path: Path) -> AppConfig:
    """Read and validate a YAML config. Raises ConfigError with a readable message."""
    try:
        with path.open(encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
    except yaml.YAMLError as exc:
        raise ConfigError(_yaml_message(path, exc)) from exc
    if data is None:
        raise ConfigError(
            f"{path} is empty. Start from one of the files in examples/ "
            "(it needs at least a profile and a sources list)."
        )
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: expected a mapping at the top level (profile:, sources:, ...)")
    try:
        return AppConfig.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(format_validation_error(path, exc)) from exc


def _yaml_message(path: Path, exc: yaml.YAMLError) -> str:
    mark = getattr(exc, "problem_mark", None)
    where = f" (line {mark.line + 1}, column {mark.column + 1})" if mark is not None else ""
    problem = getattr(exc, "problem", None) or str(exc)
    hint = ""
    if "{" in path.read_text(encoding="utf-8", errors="replace"):
        hint = '\n  Hint: quote values that contain braces, e.g. path: "output/leads-{date}.xlsx"'
    return f"{path} is not valid YAML{where}: {problem}{hint}"


def _all_field_names() -> set[str]:
    names: set[str] = set()
    models: list[type[BaseModel]] = [
        AppConfig, Profile, Criteria, LLMSettings, HttpSettings, ValidationSettings,
        OutputSettings, StateSettings, RSSSource, SubstackSource, MastodonSource,
        HackerNewsSource, GrantsGovSource, SamGovSource, NYCCityRecordSource, LARampSource,
    ]  # fmt: skip
    for model in models:
        names.update(model.model_fields)
    return names


def _loc(parts: tuple[Any, ...]) -> str:
    out = ""
    for i, part in enumerate(parts):
        if isinstance(part, int):
            out += f"[{part}]"
        elif i > 0 and isinstance(parts[i - 1], int) and part in SOURCE_TYPES:
            continue  # pydantic's discriminator tag, already implied by `type:`
        else:
            out += f".{part}" if out else str(part)
    return out or "(top level)"


def format_validation_error(path: Path, exc: ValidationError) -> str:
    count = exc.error_count()
    lines = [f"{path} has {count} problem{'' if count == 1 else 's'}:"]
    known = _all_field_names()
    for err in exc.errors():
        loc = _loc(err["loc"])
        kind = err["type"]
        value = err.get("input")
        if kind == "extra_forbidden":
            key = str(err["loc"][-1])
            guess = difflib.get_close_matches(key, known, n=1, cutoff=0.6)
            hint = f" Did you mean '{guess[0]}'?" if guess else ""
            lines.append(f"  - {loc}: unknown setting '{key}'.{hint}")
        elif kind in ("union_tag_invalid", "union_tag_not_found"):
            got = (
                f"'{value.get('type')}'"
                if isinstance(value, dict) and "type" in value
                else "missing"
            )
            lines.append(
                f"  - {loc}.type: {got} is not a source type. Use one of: {', '.join(SOURCE_TYPES)}"
            )
        elif kind in ("enum", "literal_error") and isinstance(value, str):
            expected = re.findall(r"'([^']+)'", str((err.get("ctx") or {}).get("expected", "")))
            guess = suggest(value, expected)
            hint = f" Did you mean '{guess}'?" if guess else ""
            lines.append(
                f"  - {loc}: '{value}' isn't allowed.{hint} Use one of: {', '.join(expected)}"
            )
        elif kind == "missing":
            lines.append(f"  - {loc}: required setting is missing")
        else:
            shown = repr(value) if not isinstance(value, dict | list) else type(value).__name__
            msg = err["msg"].removeprefix("Value error, ")
            got = "" if kind == "value_error" else f" (got {shown[:80]})"
            lines.append(f"  - {loc}: {msg}{got}")
    return "\n".join(lines)
