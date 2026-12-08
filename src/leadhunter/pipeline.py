"""collect -> prefilter -> skip seen -> extract (LLM) -> filter -> dedupe -> validate -> export"""

from __future__ import annotations

import asyncio
import logging
import os
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from leadhunter import filters
from leadhunter.config import AppConfig
from leadhunter.enrich import is_thin, read_thin_posts
from leadhunter.export import RunInfo, write_workbook
from leadhunter.extract import Extractor, LLMExtractor
from leadhunter.http import PoliteClient
from leadhunter.models import Lead, LinkStatus, RawLead, Rejection, RunSummary, SourceStats
from leadhunter.sources import collect_from
from leadhunter.state import SeenStore
from leadhunter.validate import validate_leads

logger = logging.getLogger(__name__)


@dataclass
class RunOptions:
    output_path: Path | None = None
    overwrite: bool = False  # only the demo rewrites its own file; real runs never overwrite
    model_label: str | None = None  # shown on the Overview instead of llm.model
    validate_links: bool = True
    collect_only: bool = False
    now: datetime | None = None
    seen_store: SeenStore | None = None
    # Called with a one-line status at each stage ("Model: batch 3/9..."). The CLI
    # prints these when stderr is a terminal, so a long local-model run doesn't look hung.
    progress: Callable[[str], None] | None = None


class OutputError(RuntimeError):
    """The workbook can't be written where the config or -o says."""


def check_output_path(path: Path) -> None:
    """Fail before any fetching or model time is spent if the workbook can't be saved."""
    if path.suffix.lower() != ".xlsx":
        raise OutputError(f"{path}: the workbook path must end in .xlsx")
    parent = path.parent
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise OutputError(f"can't create the folder {parent}: {exc.strerror or exc}") from exc
    if not os.access(parent, os.W_OK):
        raise OutputError(f"can't write to the folder {parent}")


@dataclass
class RunResult:
    summary: RunSummary
    leads: list[Lead] = field(default_factory=list)
    raw_leads: list[RawLead] = field(default_factory=list)
    rejected: list[Rejection] = field(default_factory=list)


async def run_pipeline(
    config: AppConfig,
    client: PoliteClient,
    extractor: Extractor | None,
    options: RunOptions | None = None,
) -> RunResult:
    opts = options or RunOptions()
    now = opts.now or datetime.now(UTC)
    cutoff = now - timedelta(days=config.criteria.lookback_days)
    summary = RunSummary(started_at=now)
    rejected: list[Rejection] = []
    path = opts.output_path or config.output.resolve(now)
    if not opts.collect_only and extractor is not None:
        check_output_path(path)
        if isinstance(extractor, LLMExtractor):
            await extractor.preflight()

    def progress(message: str) -> None:
        logger.info(message)
        if opts.progress is not None:
            opts.progress(message)

    # 1. Collect from every enabled source concurrently. The client spaces out
    #    requests to the same host, so concurrency here is polite.
    progress(f"Collecting from {_plural(len(config.enabled_sources), 'source')}...")
    results = await asyncio.gather(
        *(collect_from(source, client, cutoff) for source in config.enabled_sources)
    )
    raw: list[RawLead] = []
    for result in results:
        raw.extend(result.leads)
        rejected.extend(result.rejected)
        summary.by_source[result.source] = len(result.leads)
        summary.source_stats[result.source] = SourceStats(
            leads=len(result.leads),
            too_old=result.too_old,
            over_limit=result.over_limit,
            undated=result.undated,
            off_keywords=len(result.rejected),
            error=result.errors[0] if result.errors else None,
        )
        summary.errors.extend(result.errors)
        summary.errors.extend(result.warnings)
        summary.failed_sources += bool(result.errors)
    summary.raw_leads = len(raw)

    # 2. Cheap filters before spending tokens: the same post twice, amendments of one
    #    bid, items past the due date their source gives, then keywords.
    unique = filters.dedupe_raw(raw, rejected)
    before = len(rejected)
    unique = filters.collapse_reposts(unique, rejected)
    summary.reposts_collapsed = len(rejected) - before
    before = len(rejected)
    candidates = filters.prefilter(unique, config.criteria, cutoff, rejected, now=now)
    summary.closed_before_model = sum(1 for r in rejected[before:] if r.stage == "closed")
    summary.after_prefilter = len(candidates)
    if opts.seen_store is not None:
        candidates = opts.seen_store.unseen(candidates)
    summary.after_seen_filter = len(candidates)
    cap = config.llm.max_items_per_run
    if not opts.collect_only and cap is not None and len(candidates) > cap:
        # Newest first. The rest are not marked seen, so the next run picks them up.
        candidates.sort(key=lambda lead: lead.published_at or now, reverse=True)
        held = len(candidates) - cap
        candidates = candidates[:cap]
        summary.errors.append(
            f"{_plural(held, 'older item')} {'was' if held == 1 else 'were'} held for the "
            f"next run: this run is capped at llm.max_items_per_run = {cap}."
        )

    summary.sent_to_model = len(candidates)

    if opts.collect_only or extractor is None or not candidates:
        summary.finished_at = datetime.now(UTC)
        return RunResult(summary=summary, raw_leads=candidates, rejected=rejected)

    # 3a. Items with almost no text of their own (title-only bid feeds) get their
    #     posting page read, so the model sees the due date and status on it.
    if config.llm.read_thin_posts:
        thin_count = sum(1 for lead in candidates if is_thin(lead))
        if thin_count:
            progress(f"Reading {_plural(thin_count, 'posting page')} (feed gave little text)...")
        summary.thin_items, summary.thin_pages_read = await read_thin_posts(candidates, client)
        unread = summary.thin_items - summary.thin_pages_read
        if unread:
            summary.errors.append(
                f"{_plural(unread, 'item')} had almost no text in the feed and "
                f"{'its posting page' if unread == 1 else 'their posting pages'} couldn't be "
                "read; judged from the title only (marked in the Why column)."
            )

    # 3b. Structured extraction with the LLM. Long roundup posts go in parts.
    parts = filters.split_roundups(candidates, config.llm.max_chars_per_roundup)
    if isinstance(extractor, LLMExtractor):
        extractor.on_batch = lambda i, n: progress(f"Model: batch {i}/{n}...")
    progress(f"Sending {_plural(len(parts), 'item')} to the model...")
    extracted = await extractor.extract(parts)
    for lead in extracted:
        lead.found_on = now.date()
    summary.extracted = len(extracted)
    summary.llm_input_tokens = extractor.input_tokens
    summary.llm_output_tokens = extractor.output_tokens
    summary.failed_batches = len(extractor.failures)
    summary.errors.extend(extractor.failures)
    rejected.extend(extractor.rejected)

    # 4. Apply the user's criteria in code.
    kept: list[Lead] = []
    for lead in extracted:
        ok, reason = filters.meets_criteria(lead, config.criteria, now.date())
        if ok:
            kept.append(lead)
        else:
            logger.debug("Dropped %r (%s): %s", lead.title, lead.organization, reason)
            rejected.append(filters.lead_rejection(lead, "criteria", reason))
    summary.after_criteria = len(kept)

    # 5. Dedupe first so we don't check the same link twice, then check links.
    kept = filters.dedupe_leads(kept, rejected)
    summary.after_dedupe = len(kept)
    if opts.validate_links and config.validation.enabled:
        if kept:
            progress(f"Checking {_plural(len(kept), 'link')}...")
        kept = await validate_leads(kept, client, config.validation, rejected)
        summary.links_checked = True
    summary.after_validation = len(kept)
    summary.link_ok = sum(1 for lead in kept if lead.link_status is LinkStatus.OK)
    summary.link_flagged = sum(
        1 for lead in kept if lead.link_status in (LinkStatus.UNVERIFIED, LinkStatus.ROBOTS)
    )

    # 6. Export. Written even when nothing matched, so the Overview and
    #    'Filtered out' sheets still show what the run looked at.
    if not opts.overwrite:
        path = unused_path(path)
    summary.finished_at = datetime.now(UTC)
    try:
        write_workbook(
            kept,
            path,
            info=RunInfo(
                config=config,
                summary=summary,
                rejected=rejected if config.output.include_filtered_out else None,
                generated=now,
                model_label=opts.model_label,
            ),
        )
    except OSError as exc:
        raise OutputError(
            f"couldn't write {path}: {exc.strerror or exc}. Nothing was marked as seen, "
            "so the next run will read these posts again."
        ) from exc
    summary.output_path = str(path)

    # 7. Only now remember what the model read: if the export or the link check had
    #    failed, the next run would otherwise skip these posts and lose the leads.
    #    Items in a failed batch are left out so they are retried.
    if opts.seen_store is not None:
        opts.seen_store.mark_seen(answered(candidates, extractor.processed))
    return RunResult(summary=summary, leads=kept, raw_leads=candidates, rejected=rejected)


def answered(candidates: list[RawLead], processed: list[RawLead]) -> list[RawLead]:
    """Candidates the model answered for. A split roundup counts once all its parts are done."""
    whole = {lead.fingerprint for lead in processed if not lead.part_of}
    parts_done = Counter(lead.part_of for lead in processed if lead.part_of)
    parts_total = {lead.part_of: lead.part_total for lead in processed if lead.part_of}
    return [
        lead
        for lead in candidates
        if lead.fingerprint in whole
        or (
            lead.fingerprint in parts_done
            and parts_done[lead.fingerprint] == parts_total[lead.fingerprint]
        )
    ]


def _plural(n: int, word: str) -> str:
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def unused_path(path: Path) -> Path:
    """Never overwrite an earlier run: leads-2026-12-08.xlsx -> leads-2026-12-08-2.xlsx."""
    if not path.exists():
        return path
    n = 2
    while (candidate := path.with_name(f"{path.stem}-{n}{path.suffix}")).exists():
        n += 1
    return candidate
