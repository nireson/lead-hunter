from __future__ import annotations

from pathlib import Path

import pytest
from click.testing import CliRunner

from leadhunter.cli import main

ROOT = Path(__file__).parent.parent


def test_demo_command_writes_workbook(tmp_path: Path) -> None:
    out = tmp_path / "demo.xlsx"
    result = CliRunner().invoke(main, ["demo", "--output", str(out)])
    assert result.exit_code == 0, result.output
    assert "8 leads kept" in result.output
    assert f"Wrote {out}" in result.output
    assert out.exists()


def test_check_config_lists_sources() -> None:
    result = CliRunner().invoke(
        main, ["check-config", str(ROOT / "examples" / "freelance-dev.yaml")]
    )
    assert result.exit_code == 0, result.output
    assert "[hackernews] HN - Who is hiring? (contract/freelance)" in result.output
    assert "Minimum pay:  $75/hr" in result.output
    assert "Config OK." in result.output


def test_invalid_config_is_a_clean_error(tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("sources:\n  - type: nope\n")
    result = CliRunner().invoke(main, ["check-config", str(bad)])
    assert result.exit_code != 0
    assert "sources[0].type: 'nope' is not a source type" in result.output
    assert "errors.pydantic.dev" not in result.output
    assert "Traceback" not in result.output


def test_typo_in_config_is_caught_with_a_suggestion(tmp_path: Path) -> None:
    bad = tmp_path / "typo.yaml"
    bad.write_text(
        "criteria:\n  min_hourly_rte: 500\nsource:\n  - type: rss\n    url: https://a.example/f\n"
    )
    result = CliRunner().invoke(main, ["check-config", str(bad)])
    assert result.exit_code != 0
    assert "unknown setting 'min_hourly_rte'. Did you mean 'min_hourly_rate'?" in result.output
    assert "unknown setting 'source'. Did you mean 'sources'?" in result.output


def test_malformed_yaml_is_a_short_error(tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("sources: [\n  - type: rss")
    result = CliRunner().invoke(main, ["check-config", str(bad)])
    assert result.exit_code != 0
    assert "is not valid YAML (line" in result.output
    assert "Traceback" not in result.output


def test_config_with_no_sources_fails_check(tmp_path: Path) -> None:
    empty = tmp_path / "empty.yaml"
    empty.write_text("profile:\n  name: Nothing\n")
    result = CliRunner().invoke(main, ["check-config", str(empty)])
    assert result.exit_code != 0
    assert "No enabled sources" in result.output


def test_run_without_credentials_fails_before_fetching(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No key and no `ant` login: the SDK finds nothing, and the run says what to do."""
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_AUTH_TOKEN", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))  # no profile or credentials file here
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.setenv("ANTHROPIC_CONFIG_DIR", str(tmp_path / "anthropic"))
    result = CliRunner().invoke(
        main, ["run", "-c", str(ROOT / "examples" / "journalism.yaml"), "--no-state"]
    )
    assert result.exit_code != 0
    assert "ANTHROPIC_API_KEY or run 'ant auth login'" in result.output
    assert "Sources" not in result.output  # nothing was fetched
    assert result.exception is None or isinstance(result.exception, SystemExit)
