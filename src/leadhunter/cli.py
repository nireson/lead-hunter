"""Command-line interface."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from typing import Any

import click
from pydantic import ValidationError

from leadhunter.config import AppConfig, load_config
from leadhunter.extract import ClaudeExtractor, ExtractionAborted, Extractor, ReplayExtractor
from leadhunter.fixtures import FixtureTransport
from leadhunter.http import PoliteClient
from leadhunter.pipeline import RunOptions, RunResult, run_pipeline
from leadhunter.state import SeenStore

DEMO_NOW = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


def _demo_dir() -> Path:
    return Path(str(files("leadhunter") / "demo_data"))


@click.group()
@click.option("-v", "--verbose", is_flag=True, help="Show progress and debug logging.")
def main(verbose: bool) -> None:
    """Find leads (jobs, gigs, calls for pitches) that match a YAML config."""
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
    )
    if not verbose:
        logging.getLogger("httpx").setLevel(logging.WARNING)


@main.command()
@click.option(
    "-c",
    "--config",
    "config_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    required=True,
)
@click.option("-o", "--output", type=click.Path(dir_okay=False, path_type=Path), default=None)
@click.option("--no-validate", is_flag=True, help="Skip the link check.")
@click.option("--no-state", is_flag=True, help="Ignore the seen-leads cache for this run.")
@click.option(
    "--collect-only", is_flag=True, help="Collect and pre-filter, but don't call the LLM."
)
def run(
    config_path: Path, output: Path | None, no_validate: bool, no_state: bool, collect_only: bool
) -> None:
    """Collect, extract, filter and export leads using CONFIG."""
    config = _load(config_path)
    store = None
    if not no_state and config.state.path:
        store = SeenStore(Path(config.state.path))
    extractor: Extractor | None = None
    if not collect_only:
        extractor = ClaudeExtractor(config.llm, config.profile, config.criteria)

    async def go() -> RunResult:
        async with PoliteClient(config.http) as client:
            return await run_pipeline(
                config,
                client,
                extractor,
                RunOptions(
                    output_path=output,
                    validate_links=not no_validate,
                    collect_only=collect_only,
                    seen_store=store,
                ),
            )

    try:
        result = _run_async(go)
    finally:
        if store is not None:
            store.close()
    _report(result, collect_only=collect_only)


@main.command()
@click.option(
    "-o",
    "--output",
    type=click.Path(dir_okay=False, path_type=Path),
    default=Path("output/demo-leads.xlsx"),
    show_default=True,
)
@click.option(
    "--live-llm",
    is_flag=True,
    help="Send the fixture leads to Claude instead of replaying recorded answers.",
)
def demo(output: Path, live_llm: bool) -> None:
    """Run the full pipeline offline against bundled synthetic fixtures."""
    data = _demo_dir()
    config = _load(data / "config.yaml")
    transport = FixtureTransport.from_file(data / "routes.json")
    extractor: Extractor
    if live_llm:
        extractor = ClaudeExtractor(
            config.llm, config.profile, config.criteria, today=DEMO_NOW.date()
        )
    else:
        extractor = ReplayExtractor.from_file(data / "extractions.json")

    async def go() -> RunResult:
        async with PoliteClient(config.http, transport=transport) as client:
            return await run_pipeline(
                config, client, extractor, RunOptions(output_path=output, now=DEMO_NOW)
            )

    _report(_run_async(go))


@main.command("check-config")
@click.argument("config_path", type=click.Path(exists=True, dir_okay=False, path_type=Path))
def check_config(config_path: Path) -> None:
    """Validate a config file and list its sources."""
    config = _load(config_path)
    click.echo(f"{config.profile.name}: {len(config.enabled_sources)} enabled source(s)")
    for source in config.sources:
        state = "" if source.enabled else "  (disabled)"
        click.echo(f"  - [{source.type}] {source.display_name}{state}")
    criteria = config.criteria
    if criteria.min_hourly_rate is not None:
        click.echo(f"Minimum pay: ${criteria.min_hourly_rate:.0f}/hr")
    click.echo(f"Remote only: {'yes' if criteria.remote_only else 'no'}")
    click.echo(f"Model: {config.llm.model}")


def _run_async(go: Callable[[], Coroutine[Any, Any, RunResult]]) -> RunResult:
    try:
        return asyncio.run(go())
    except ExtractionAborted as exc:
        raise click.ClickException(str(exc)) from exc


def _load(path: Path) -> AppConfig:
    try:
        return load_config(path)
    except ValidationError as exc:
        raise click.ClickException(f"Invalid config {path}:\n{exc}") from exc


def _report(result: RunResult, *, collect_only: bool = False) -> None:
    s = result.summary
    click.echo("Sources:")
    for name, count in s.by_source.items():
        click.echo(f"  {count:>4}  {name}")
    click.echo("Funnel:")
    rows = [
        ("collected", s.raw_leads),
        ("after keyword/date filter", s.after_prefilter),
        ("not seen before", s.after_seen_filter),
    ]
    if not collect_only:
        rows += [
            ("opportunities extracted", s.extracted),
            ("meet your criteria", s.after_criteria),
            ("after de-duplication", s.after_dedupe),
            ("with a working link", s.after_validation),
        ]
    for label, count in rows:
        click.echo(f"  {count:>4}  {label}")
    if s.llm_input_tokens:
        click.echo(f"LLM tokens: {s.llm_input_tokens:,} in / {s.llm_output_tokens:,} out")
    for error in s.errors:
        click.echo(f"  ! {error}", err=True)
    if collect_only:
        for lead in result.raw_leads:
            click.echo(f"  - {lead.title or lead.text[:60]!r}  {lead.url}")
    elif s.output_path:
        click.echo(f"Wrote {len(result.leads)} leads to {s.output_path}")
    else:
        click.echo("No leads matched; nothing written.")
