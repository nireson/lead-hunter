from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from leadhunter.config import (
    DEFAULT_MODEL,
    AppConfig,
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
        ROOT / "src" / "leadhunter" / "demo_data" / "config.yaml",
    ],
)
def test_bundled_configs_load(path: Path) -> None:
    config = load_config(path)
    assert config.enabled_sources
    assert config.llm.model == DEFAULT_MODEL


def test_defaults_are_sensible() -> None:
    config = AppConfig()
    assert config.llm.model == "claude-haiku-5-5"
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
