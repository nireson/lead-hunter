"""Command-line interface."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime
from importlib.resources import files
from pathlib import Path
from typing import Any

import click

from leadhunter.config import SOURCE_TYPES, AppConfig, ConfigError, load_config
from leadhunter.extract import ExtractionAborted, Extractor, ReplayExtractor, make_extractor
from leadhunter.fixtures import FixtureTransport
from leadhunter.http import PoliteClient
from leadhunter.pipeline import OutputError, RunOptions, RunResult, run_pipeline
from leadhunter.report import write_html
from leadhunter.state import SeenStore, config_scope

DEMO_NOW = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
OLLAMA_URL = "http://localhost:11434/v1"
NOISY_LOGGERS = ("httpx", "httpcore", "asyncio", "anthropic", "hpack", "charset_normalizer")

EPILOG = """\b
Examples:
  lead-hunter demo
  lead-hunter demo --agency
  lead-hunter check-config examples/journalism.yaml
  lead-hunter run -c examples/journalism.yaml --collect-only
  lead-hunter run -c examples/journalism.yaml --ollama qwen3.5:9b
  lead-hunter run -c examples/site-contractor.yaml --from-snapshot snapshots/2026-12-08
"""


def _demo_dir() -> Path:
    return Path(str(files("leadhunter") / "demo_data"))


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def _set_verbose(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.WARNING,
        format="%(levelname)s %(name)s: %(message)s",
        force=True,
    )
    for name in NOISY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)


VERBOSE_HELP = "Log each step and why each lead was dropped."


def _verbose_callback(ctx: click.Context, param: click.Parameter, value: bool) -> None:
    if value:
        _set_verbose(True)


# -v works before or after the subcommand: `lead-hunter -v run ...` or `lead-hunter run -v ...`.
verbose_option = click.option(
    "-v",
    "--verbose",
    is_flag=True,
    expose_value=False,
    is_eager=True,
    callback=_verbose_callback,
    help=VERBOSE_HELP,
)


@click.group(epilog=EPILOG)
@click.version_option(
    package_name="lead-hunter", prog_name="lead-hunter", message="%(prog)s %(version)s"
)
@click.option("-v", "--verbose", is_flag=True, help=VERBOSE_HELP)
def main(verbose: bool) -> None:
    """Find leads (contracts, grants, RFPs, jobs, calls for pitches) that match a YAML config."""
    _set_verbose(verbose)


def _progress_printer() -> Any:
    """One dim status line per stage on stderr, only when a person is watching."""
    if not sys.stderr.isatty() or logging.getLogger().isEnabledFor(logging.INFO):
        return None  # -v already logs each stage; cron output stays clean

    def show(message: str) -> None:
        click.echo(click.style(f"  {message}", dim=True), err=True)

    return show


ollama_option = click.option(
    "--ollama",
    "ollama_model",
    metavar="MODEL",
    default=None,
    help=f"Use a local Ollama model (e.g. qwen3.5:9b) at {OLLAMA_URL} instead of llm: settings.",
)


def _apply_ollama(config: AppConfig, model: str | None) -> None:
    if model:
        config.llm.provider = "openai"
        config.llm.model = model
        config.llm.base_url = OLLAMA_URL
        config.llm.api_key_env = None
        config.llm.reasoning_effort = config.llm.reasoning_effort or "none"


@main.command()
@click.option(
    "-c",
    "--config",
    "config_path",
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    required=True,
    help="YAML config describing what to look for and where.",
)
@click.option(
    "-o",
    "--output",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Workbook path (default: output.path in the config). If the file already "
    "exists, -2, -3 ... is added to the name; an earlier workbook is never overwritten.",
)
@click.option("--no-validate", is_flag=True, help="Skip the link check.")
@click.option("--no-state", is_flag=True, help="Ignore the seen-leads cache for this run.")
@click.option(
    "--collect-only", is_flag=True, help="Collect and pre-filter, but don't call the LLM."
)
@click.option(
    "--strict", is_flag=True, help="Exit non-zero if any source fails, not only all of them."
)
@click.option(
    "--from-snapshot",
    "snapshot_dir",
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    default=None,
    help="Read sources from a saved snapshot (e.g. snapshots/2026-12-08) instead of the "
    "network, as of the day it was taken. Replays the recorded model answers (see "
    "--answers) unless --live or --ollama is given. No network, no key.",
)
@click.option(
    "--answers",
    "answers_model",
    metavar="MODEL",
    default=None,
    help="With --from-snapshot: which recorded model's answers to replay, e.g. "
    "claude-haiku-5-5 or qwen3.5-9b. Default: the snapshot's default_answers.",
)
@click.option(
    "--live",
    is_flag=True,
    help="With --from-snapshot: call the model in llm: settings (Claude by default; uses "
    "ANTHROPIC_API_KEY or your 'ant auth login') instead of replaying recorded answers.",
)
@click.option(
    "--record",
    is_flag=True,
    help="With --from-snapshot and --live or --ollama: save the model's answers and token "
    "usage into the snapshot so the run can be replayed offline.",
)
@click.option(
    "--html",
    "html_path",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Also write a single-file HTML lead board (sortable, filterable, with the reason "
    "for each score and what was filtered out). Overwritten each run.",
)
@ollama_option
@verbose_option
def run(
    config_path: Path,
    output: Path | None,
    no_validate: bool,
    no_state: bool,
    collect_only: bool,
    strict: bool,
    snapshot_dir: Path | None,
    answers_model: str | None,
    live: bool,
    record: bool,
    html_path: Path | None,
    ollama_model: str | None,
) -> None:
    """Collect, extract, filter and export leads.

    Exits with status 1 when every source failed or an LLM batch failed, so a
    cron job or CI schedule notices a broken run.
    """
    config = _load(config_path)
    _apply_ollama(config, ollama_model)
    _require_sources(config)
    if html_path is not None and collect_only:
        raise click.ClickException("--html needs a model run; drop --collect-only.")
    if snapshot_dir is not None:
        _run_snapshot(
            config,
            config_path,
            snapshot_dir,
            output,
            SnapshotModel(ollama_model, live or bool(ollama_model), answers_model),
            record,
            collect_only,
            html_path,
        )
        return
    if record or live or answers_model:
        raise click.ClickException("--record, --live and --answers only work with --from-snapshot.")
    if collect_only and output is not None:
        click.echo(
            click.style(
                "Note: -o is ignored with --collect-only (no workbook is written).", dim=True
            ),
            err=True,
        )
    extractor: Extractor | None = None
    if not collect_only:
        extractor = _make_extractor(config)
    store = None
    if not no_state and config.state.path:
        store = SeenStore(Path(config.state.path), config_scope(config))

    _header(config, collect_only=collect_only)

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
                    progress=_progress_printer(),
                ),
            )

    started = time.monotonic()
    try:
        result = _run_async(go)
    finally:
        if store is not None:
            store.close()
    _report(result, collect_only=collect_only, seconds=time.monotonic() - started)
    _write_board(result, config, html_path, now=None)

    s = result.summary
    sources = len(config.enabled_sources)
    if s.failed_batches or (s.failed_sources and (strict or s.failed_sources == sources)):
        raise SystemExit(1)


@dataclass(frozen=True)
class SnapshotModel:
    """Which model answers a snapshot run: a live one, or recorded answers."""

    ollama: str | None
    live: bool
    answers: str | None


def _answers_slug(model: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "-", model)


def _run_snapshot(
    config: AppConfig,
    config_path: Path,
    snapshot_dir: Path,
    output: Path | None,
    which: SnapshotModel,
    record: bool,
    collect_only: bool,
    html_path: Path | None = None,
) -> None:
    """Run a config against a saved snapshot: same code path, files instead of the network."""
    manifest_path = snapshot_dir / "snapshot.json"
    routes = snapshot_dir / "routes.json"
    if not manifest_path.exists() or not routes.exists():
        raise click.ClickException(
            f"{snapshot_dir} is not a snapshot (needs snapshot.json and routes.json). "
            "Make one with scripts/fetch_snapshot.py."
        )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    now = datetime.fromisoformat(manifest["retrieved_at"]).astimezone(UTC)
    default_answers = which.answers or manifest.get("default_answers") or config.llm.model
    answers_dir = _answers_slug(config.llm.model if which.live else default_answers)
    answers_path = snapshot_dir / "answers" / answers_dir / f"{config_path.stem}.json"
    config.http.min_delay_seconds = 0  # nothing is fetched from a real host
    extractor: Extractor | None = None
    model_label: str | None = None
    if record and not which.live:
        raise click.ClickException(
            "--record needs --live or --ollama MODEL: it saves a live model's answers."
        )
    if collect_only:
        pass
    elif which.live:
        extractor = _make_extractor(config, today=now.date())
        if record:
            extractor.recorder = {}  # type: ignore[attr-defined]
    elif answers_path.exists():
        saved = json.loads(answers_path.read_text(encoding="utf-8"))
        extractor = ReplayExtractor(saved["answers"])
        model_label = (
            f"{saved.get('model', 'model')} answers recorded {saved.get('recorded', '?')}, "
            "replayed (no model called)"
        )
    else:
        raise click.ClickException(
            f"No recorded answers at {answers_path}. Run once with --live --record "
            "(or --ollama MODEL --record), or with --live to call the model without saving."
        )
    if output is None and not collect_only:
        output = Path("output") / f"{config_path.stem}-snapshot-{now.date().isoformat()}.xlsx"
    snapshot_name = manifest.get("name") or snapshot_dir.name
    click.echo(
        click.style(
            f"Snapshot {snapshot_name}: sources as retrieved {manifest['retrieved_at']}; "
            "no network.",
            dim=True,
        )
    )
    _header(config, collect_only=collect_only, replayed=model_label)
    transport = FixtureTransport.from_file(routes)

    async def go() -> RunResult:
        async with PoliteClient(config.http, transport=transport) as client:
            return await run_pipeline(
                config,
                client,
                extractor,
                RunOptions(
                    output_path=output,
                    now=now,
                    overwrite=True,
                    validate_links=False,  # offline: posting pages aren't in the snapshot
                    collect_only=collect_only,
                    model_label=model_label,
                    progress=_progress_printer(),
                ),
            )

    started = time.monotonic()
    result = _run_async(go)
    seconds = time.monotonic() - started
    _report(result, collect_only=collect_only, seconds=seconds)
    _write_board(result, config, html_path, now=now, model_label=model_label)
    recorder = getattr(extractor, "recorder", None)
    if record and recorder is not None:
        answers_path.parent.mkdir(parents=True, exist_ok=True)
        saved = {
            "model": config.llm.model,
            "recorded": datetime.now(UTC).date().isoformat(),
            "config": config_path.name,
            "note": "Answers the model gave for each item in this snapshot, saved so the "
            "run can be replayed offline. Model-written text, not edited.",
            "run": _usage_record(extractor, seconds),
            "answers": dict(sorted(recorder.items())),
        }
        answers_path.write_text(json.dumps(saved, indent=1, ensure_ascii=False) + "\n")
        click.echo(click.style(f"Saved {len(recorder)} answers to {answers_path}", fg="green"))
    if result.summary.failed_batches:
        raise SystemExit(1)


def _usage_record(extractor: Any, seconds: float) -> dict[str, Any]:
    """Token usage and wall-clock time of a recorded run, as the API reported them."""
    record: dict[str, Any] = {
        "seconds": round(seconds, 1),
        "input_tokens": extractor.input_tokens,
        "output_tokens": extractor.output_tokens,
    }
    log = getattr(extractor, "usage_log", None)
    if log is not None:
        record["calls"] = len(log)
        record["cache_read_input_tokens"] = extractor.cache_read_tokens
        record["cache_creation_input_tokens"] = extractor.cache_write_tokens
        record["usage_per_call"] = log
    return record


def _write_board(
    result: RunResult,
    config: AppConfig,
    html_path: Path | None,
    *,
    now: datetime | None,
    model_label: str | None = None,
) -> None:
    if html_path is None:
        return
    # Even when the run stopped early (nothing new to send to the model), write the board,
    # so a stale one from an earlier run is replaced by the empty state.
    write_html(
        html_path,
        result.leads,
        result.rejected,
        result.summary,
        title=config.profile.name,
        generated=now or result.summary.started_at,
        model_label=model_label or config.llm.label,
    )
    click.echo(click.style(f"Wrote {html_path}", fg="green", bold=True))


@main.command()
@click.option(
    "-o",
    "--output",
    type=click.Path(dir_okay=False, path_type=Path),
    default=None,
    help="Where to write the demo workbook (overwritten each time). Default: "
    "output/demo-leads.xlsx, or output/demo-agency-leads.xlsx with --agency.",
)
@click.option(
    "--agency",
    is_flag=True,
    help="Small-business sample instead of journalism: grants, city RFPs and contract posts.",
)
@click.option(
    "--live-llm",
    is_flag=True,
    help="Send the sample posts to Claude (ANTHROPIC_API_KEY or 'ant auth login') "
    "instead of replaying.",
)
@ollama_option
@verbose_option
def demo(output: Path | None, agency: bool, live_llm: bool, ollama_model: str | None) -> None:
    """Run offline on bundled sample data (no key needed)."""
    data = _demo_dir() / "agency" if agency else _demo_dir()
    config = _load(data / "config.yaml")
    output = output or Path(config.output.path)
    transport = FixtureTransport.from_file(data / "routes.json")
    extractor: Extractor
    live = live_llm or bool(ollama_model)
    if live:
        _apply_ollama(config, ollama_model)
        extractor = _make_extractor(config, today=DEMO_NOW.date())
    else:
        extractor = ReplayExtractor.from_file(data / "extractions.json")
    _header(config, demo=not live)

    async def go() -> RunResult:
        async with PoliteClient(config.http, transport=transport) as client:
            return await run_pipeline(
                config,
                client,
                extractor,
                RunOptions(
                    output_path=output,
                    now=DEMO_NOW,
                    overwrite=True,
                    model_label=None if live else "sample answers, replayed (no model called)",
                    progress=_progress_printer() if live else None,
                ),
            )

    started = time.monotonic()
    _report(_run_async(go), seconds=time.monotonic() - started)


@main.command("check-config")
@click.argument("config_path", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@verbose_option
def check_config(config_path: Path) -> None:
    """Validate a config file and summarize what it will do."""
    config = _load(config_path)
    enabled = len(config.enabled_sources)
    click.echo(click.style(config.profile.name, bold=True))
    click.echo(_heading(f"Sources ({enabled} enabled)"))
    for source in config.sources:
        state = "" if source.enabled else "  (disabled)"
        click.echo(f"  - [{source.type}] {source.display_name}{state}")
    c = config.criteria
    rate = f"${c.min_hourly_rate:.0f}/hr" if c.min_hourly_rate is not None else "any"
    click.echo(_heading("Settings"))
    click.echo(
        f"  Minimum pay:  {rate} (no stated pay: {'kept' if c.include_unknown_pay else 'dropped'})"
    )
    click.echo(f"  Remote only:  {'yes' if c.remote_only else 'no'}")
    click.echo(f"  Lead types:   {', '.join(t.label for t in c.lead_types)}")
    click.echo(f"  Lookback:     {c.lookback_days} days")
    if not c.drop_past_deadlines:
        click.echo("  Deadlines:    leads past their deadline are kept")
    click.echo(f"  Model:        {config.llm.label} ({config.llm.provider})")
    click.echo(f"  Output:       {config.output.resolve(datetime.now(UTC))} (never overwritten)")
    if config.state.path:
        click.echo(f"  Seen cache:   {config.state.path}")
    _require_sources(config)
    click.echo(click.style("Config OK.", fg="green"))


def _require_sources(config: AppConfig) -> None:
    if not config.enabled_sources:
        raise click.ClickException(
            "No enabled sources. Add at least one entry under `sources:` "
            f"(types: {', '.join(SOURCE_TYPES)})."
        )


def _make_extractor(config: AppConfig, **kwargs: Any) -> Extractor:
    try:
        return make_extractor(config.llm, config.profile, config.criteria, **kwargs)
    except ExtractionAborted as exc:
        raise click.ClickException(str(exc)) from exc


def _run_async(go: Callable[[], Coroutine[Any, Any, RunResult]]) -> RunResult:
    try:
        return asyncio.run(go())
    except (ExtractionAborted, OutputError) as exc:
        raise click.ClickException(str(exc)) from exc


def _load(path: Path) -> AppConfig:
    try:
        return load_config(path)
    except ConfigError as exc:
        raise click.ClickException(str(exc)) from exc


def _header(
    config: AppConfig,
    *,
    collect_only: bool = False,
    demo: bool = False,
    replayed: str | None = None,
) -> None:
    c = config.criteria
    parts = [config.profile.name]
    if c.min_hourly_rate is not None:
        parts.append(f"min ${c.min_hourly_rate:.0f}/hr")
    if c.remote_only:
        parts.append("remote only")
    parts.append(f"last {c.lookback_days} days")
    if collect_only:
        parts.append("collect only, no LLM")
    elif replayed:
        parts.append(replayed)
    elif demo:
        parts.append("sample model answers, replayed")
    else:
        parts.append(config.llm.label)
    click.echo(click.style(" | ".join(parts), bold=True))


def _heading(text: str) -> str:
    return "\n" + click.style(text, bold=True, fg="blue")


def _duration(seconds: float) -> str:
    if seconds < 1:
        return "under a second"
    if seconds < 90:
        return f"{seconds:.0f}s"
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes}m {rest:02d}s"


def _report(result: RunResult, *, collect_only: bool = False, seconds: float = 0.0) -> None:
    s = result.summary
    dim = {"dim": True}
    click.echo(_heading("Sources"))
    for name, stats in s.source_stats.items():
        note = ""
        if stats.error:
            note = click.style("  failed (see below)", fg="red")
        else:
            notes = []
            if stats.too_old:
                notes.append(f"{stats.too_old} older than lookback")
            if stats.over_limit:
                notes.append(f"{stats.over_limit} more over the source's limit")
            if stats.undated:
                notes.append(f"{stats.undated} with no date in the feed")
            if stats.off_keywords:
                notes.append(f"{stats.off_keywords} more didn't match its keywords")
            if notes:
                note = click.style(f"  ({'; '.join(notes)})", **dim)
        click.echo(f"  {stats.leads:>4}  {name}{note}")

    click.echo(_heading("Funnel"))
    rows = [
        ("collected", s.raw_leads),
        ("after keyword/date/duplicate filter", s.after_prefilter),
        ("not seen in an earlier run", s.after_seen_filter),
    ]
    if not collect_only:
        if s.sent_to_model and s.sent_to_model != s.after_seen_filter:
            rows.append(("sent to the model (llm.max_items_per_run)", s.sent_to_model))
        rows += [
            ("opportunities the model found", s.extracted),
            ("meet your criteria", s.after_criteria),
            ("after de-duplication", s.after_dedupe),
            (
                "after link check" if s.links_checked else "kept (links not checked)",
                s.after_validation,
            ),
        ]
    previous: int | None = None
    for label, count in rows:
        delta = ""
        if previous is not None and count != previous:
            delta = click.style(f"  ({count - previous:+d})", **dim)
        click.echo(f"  {count:>4}  {label}{delta}")
        if label.startswith("after keyword") and (s.closed_before_model or s.reposts_collapsed):
            click.echo(
                click.style(
                    f"        ({s.closed_before_model} closed per source, "
                    f"{s.reposts_collapsed} re-posts folded into the newest notice)",
                    **dim,
                )
            )
        previous = count
    if not collect_only and s.after_validation and s.links_checked:
        click.echo(click.style(f"        links: {s.link_ok} OK, {s.link_flagged} flagged", **dim))

    if s.llm_input_tokens:
        click.echo(
            click.style(
                f"\nLLM tokens: {s.llm_input_tokens:,} in / {s.llm_output_tokens:,} out", **dim
            )
        )
    if s.errors:
        click.echo(click.style("\nProblems", fg="red", bold=True), err=True)
        for error in s.errors:
            click.echo(f"  ! {error}", err=True)

    click.echo()
    if collect_only:
        for lead in result.raw_leads:
            click.echo(f"  - {lead.title or lead.text[:60]!r}  {lead.url}")
        click.echo(
            f"{_plural(len(result.raw_leads), 'item')} would go to the model "
            f"({s.raw_leads} collected). Took {_duration(seconds)}; no model was called and "
            "no workbook was written."
        )
    elif s.output_path:
        dropped = len(result.rejected)
        click.echo(
            f"{_plural(len(result.leads), 'lead')} kept. "
            f"{_plural(dropped, 'row')} on the 'Filtered out' sheet say what was dropped "
            f"and why. Took {_duration(seconds)}."
        )
        click.echo(click.style(f"Wrote {s.output_path}", fg="green", bold=True))
    else:
        click.echo("Nothing new to send to the model; no workbook written.")
