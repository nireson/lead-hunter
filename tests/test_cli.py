from __future__ import annotations

from pathlib import Path

from click.testing import CliRunner

from leadhunter.cli import main

ROOT = Path(__file__).parent.parent


def test_demo_command_writes_workbook(tmp_path: Path) -> None:
    out = tmp_path / "demo.xlsx"
    result = CliRunner().invoke(main, ["demo", "--output", str(out)])
    assert result.exit_code == 0, result.output
    assert "Wrote 6 leads" in result.output
    assert out.exists()


def test_check_config_lists_sources() -> None:
    result = CliRunner().invoke(
        main, ["check-config", str(ROOT / "examples" / "freelance-dev.yaml")]
    )
    assert result.exit_code == 0, result.output
    assert "[hackernews] HN - freelance python" in result.output
    assert "Minimum pay: $75/hr" in result.output


def test_invalid_config_is_a_clean_error(tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text("sources:\n  - type: nope\n")
    result = CliRunner().invoke(main, ["check-config", str(bad)])
    assert result.exit_code != 0
    assert "Invalid config" in result.output
