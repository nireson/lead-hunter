from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError

from leadhunter.config import (
    DEFAULT_MODEL,
    AppConfig,
    ConfigError,
    HackerNewsSource,
    MastodonSource,
    SubstackSource,
    load_config,
)

ROOT = Path(__file__).parent.parent


@pytest.mark.parametrize(
    "path",
    [
        ROOT / "examples" / "journalism.yaml",
        ROOT / "examples" / "freelance-dev.yaml",
        ROOT / "examples" / "agency-leads.yaml",
        ROOT / "examples" / "ollama.yaml",
        ROOT / "src" / "leadhunter" / "demo_data" / "config.yaml",
    ],
)
def test_bundled_configs_load(path: Path) -> None:
    config = load_config(path)
    assert config.enabled_sources
    assert config.llm.model


def test_unknown_keys_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "typo.yaml"
    path.write_text("criteria:\n  remote-only: true\n")
    with pytest.raises(
        ConfigError, match=r"unknown setting 'remote-only'\. Did you mean 'remote_only'"
    ):
        load_config(path)


@pytest.mark.parametrize(
    "value", ["journojobs", "journojobs.substack.com", "https://journojobs.substack.com/"]
)
def test_substack_publication_is_normalized(value: str) -> None:
    source = SubstackSource(type="substack", publication=value)
    assert source.url == "https://journojobs.substack.com/feed"


def test_rss_url_must_be_a_url() -> None:
    with pytest.raises(ValidationError, match="full http"):
        AppConfig.model_validate({"sources": [{"type": "rss", "url": "not-a-url"}]})


def test_batch_size_is_capped() -> None:
    with pytest.raises(ValidationError):
        AppConfig.model_validate({"llm": {"batch_size": 50}})


def test_defaults_are_sensible() -> None:
    config = AppConfig()
    assert config.llm.model == DEFAULT_MODEL == "claude-haiku-5-5"
    assert config.http.min_delay_seconds >= 1
    assert config.validation.enabled


def test_source_types_are_discriminated() -> None:
    config = AppConfig.model_validate(
        {
            "sources": [
                {"type": "substack", "publication": "examplepub"},
                {"type": "mastodon", "instance": "social.example.net", "hashtag": "#hiring"},
                {"type": "hackernews", "story_id": 123},
            ]
        }
    )
    substack, mastodon, hn = config.sources
    assert isinstance(substack, SubstackSource)
    assert substack.url == "https://examplepub.substack.com/feed"
    assert isinstance(mastodon, MastodonSource)
    assert mastodon.hashtag == "hiring"
    assert isinstance(hn, HackerNewsSource)
    assert hn.display_name == "Hacker News thread 123"


def test_unknown_source_type_is_rejected() -> None:
    with pytest.raises(ValidationError):
        AppConfig.model_validate({"sources": [{"type": "scrape-everything", "url": "x"}]})


def test_disabled_sources_are_skipped() -> None:
    config = AppConfig.model_validate(
        {
            "sources": [
                {"type": "rss", "url": "https://a.example.org/feed", "enabled": False},
                {"type": "rss", "url": "https://b.example.org/feed"},
            ]
        }
    )
    assert [s.display_name for s in config.enabled_sources] == ["https://b.example.org/feed"]


def test_output_path_substitutes_date(tmp_path: Path) -> None:
    config = AppConfig.model_validate({"output": {"path": "out/leads-{date}.xlsx"}})
    resolved = config.output.resolve(date(2026, 11, 20), base=tmp_path)
    assert resolved == tmp_path / "out" / "leads-2026-11-20.xlsx"


def test_output_path_substitutes_time() -> None:
    config = AppConfig.model_validate({"output": {"path": "leads-{date}-{time}.xlsx"}})
    resolved = config.output.resolve(datetime(2026, 11, 20, 9, 5, tzinfo=UTC))
    assert resolved == Path("leads-2026-11-20-0905.xlsx")
