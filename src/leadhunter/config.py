"""YAML configuration: what to look for, where to look, and how to filter."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Annotated, Literal

import yaml
from pydantic import BaseModel, Field, field_validator

from leadhunter.models import LeadType

DEFAULT_MODEL = "claude-haiku-5-5"
DEFAULT_USER_AGENT = "lead-hunter/0.1 (polite RSS and API reader)"


class Profile(BaseModel):
    name: str = "Lead search"
    description: str = Field(
        default="",
        description="Plain-language description of what you want. Sent to the LLM verbatim.",
    )


class Criteria(BaseModel):
    lookback_days: int = Field(default=14, ge=1)
    include_keywords: list[str] = Field(
        default_factory=list,
        description="Cheap pre-filter before the LLM: a lead must contain at least one of these.",
    )
    exclude_keywords: list[str] = Field(default_factory=list)
    min_hourly_rate: float | None = Field(
        default=None,
        description="Minimum USD/hour. The LLM normalizes salaries and per-piece rates.",
    )
    include_unknown_pay: bool = True
    remote_only: bool = False
    lead_types: list[LeadType] = Field(default_factory=lambda: list(LeadType))
    min_confidence: float = Field(default=0.6, ge=0.0, le=1.0)


class LLMSettings(BaseModel):
    model: str = DEFAULT_MODEL
    batch_size: int = Field(default=10, ge=1, le=50)
    max_chars_per_lead: int = Field(default=4000, ge=200)
    max_tokens: int = Field(default=8000, ge=512)


class HttpSettings(BaseModel):
    user_agent: str = DEFAULT_USER_AGENT
    min_delay_seconds: float = Field(
        default=2.0, ge=0.0, description="Minimum gap between requests to the same host."
    )
    timeout_seconds: float = Field(default=20.0, gt=0)
    max_retries: int = Field(default=2, ge=0, le=5)


class ValidationSettings(BaseModel):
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


class OutputSettings(BaseModel):
    path: str = "output/leads-{date}.xlsx"

    def resolve(self, today: date, base: Path | None = None) -> Path:
        path = Path(self.path.replace("{date}", today.isoformat()))
        if base is not None and not path.is_absolute():
            path = base / path
        return path


class StateSettings(BaseModel):
    path: str | None = ".lead-hunter/state.sqlite3"


# --- Sources -----------------------------------------------------------------


class _SourceBase(BaseModel):
    name: str | None = None
    enabled: bool = True


class RSSSource(_SourceBase):
    type: Literal["rss"]
    url: str

    @property
    def display_name(self) -> str:
        return self.name or self.url


class SubstackSource(_SourceBase):
    """Shorthand for a Substack publication's public RSS feed."""

    type: Literal["substack"]
    publication: str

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
    limit: int = Field(default=50, ge=1, le=200)

    @property
    def display_name(self) -> str:
        if self.name:
            return self.name
        if self.story_id:
            return f"Hacker News thread {self.story_id}"
        return f"Hacker News: {self.query}"


SourceConfig = Annotated[
    RSSSource | SubstackSource | MastodonSource | HackerNewsSource,
    Field(discriminator="type"),
]


class AppConfig(BaseModel):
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


def load_config(path: Path) -> AppConfig:
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    return AppConfig.model_validate(data)
