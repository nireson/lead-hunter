"""collect -> prefilter -> skip seen -> extract (LLM) -> filter -> dedupe -> validate -> export"""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from leadhunter import filters
from leadhunter.config import AppConfig
from leadhunter.export import RunInfo, write_workbook
from leadhunter.extract import Extractor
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

    # 1. Collect from every enabled source concurrently. The client spaces out
    #    requests to the same host, so concurrency here is polite.
    results = await asyncio.gather(
        *(collect_from(source, client, cutoff) for source in config.enabled_sources)
    )
    raw: list[RawLead] = []
    for result in results:
        raw.extend(result.leads)
        summary.by_source[result.source] = len(result.leads)
        summary.source_stats[result.source] = SourceStats(
            leads=len(result.leads),
            too_old=result.too_old,
            error=result.errors[0] if result.errors else None,
        )
        summary.errors.extend(result.errors)
        summary.errors.extend(result.warnings)
        summary.failed_sources += bool(result.errors)
    summary.raw_leads = len(raw)

    # 2. Cheap filters before spending tokens.
    candidates = filters.prefilter(
        filters.dedupe_raw(raw, rejected), config.criteria, cutoff, rejected
    )
    summary.after_prefilter = len(candidates)
    if opts.seen_store is not None:
        candidates = opts.seen_store.unseen(candidates)
    summary.after_seen_filter = len(candidates)

    if opts.collect_only or extractor is None or not candidates:
        summary.finished_at = datetime.now(UTC)
        return RunResult(summary=summary, raw_leads=candidates, rejected=rejected)

    # 3. Structured extraction with the LLM. Long roundup posts go in parts.
    extracted = await extractor.extract(
        filters.split_roundups(candidates, config.llm.max_chars_per_roundup)
    )
    for lead in extracted:
        lead.found_on = now.date()
    summary.extracted = len(extracted)
    summary.llm_input_tokens = extractor.input_tokens
    summary.llm_output_tokens = extractor.output_tokens
    summary.failed_batches = len(extractor.failures)
    summary.errors.extend(extractor.failures)
    rejected.extend(extractor.rejected)
    if opts.seen_store is not None:
        # Only items the model fully answered for. A failed batch is retried next run.
        opts.seen_store.mark_seen(answered(candidates, extractor.processed))

    # 4. Apply the user's criteria in code.
    kept: list[Lead] = []
    for lead in extracted:
        ok, reason = filters.meets_criteria(lead, config.criteria)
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
        kept = await validate_leads(kept, client, config.validation, rejected)
    summary.after_validation = len(kept)
    summary.link_ok = sum(1 for lead in kept if lead.link_status is LinkStatus.OK)
    summary.link_flagged = sum(
        1 for lead in kept if lead.link_status in (LinkStatus.UNVERIFIED, LinkStatus.ROBOTS)
    )

    # 6. Export. Written even when nothing matched, so the Overview and
    #    'Filtered out' sheets still show what the run looked at.
    path = opts.output_path or config.output.resolve(now)
    if not opts.overwrite:
        path = unused_path(path)
    summary.finished_at = datetime.now(UTC)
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
    summary.output_path = str(path)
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


def unused_path(path: Path) -> Path:
    """Never overwrite an earlier run: leads-2026-12-08.xlsx -> leads-2026-12-08-2.xlsx."""
    if not path.exists():
        return path
    n = 2
    while (candidate := path.with_name(f"{path.stem}-{n}{path.suffix}")).exists():
        n += 1
    return candidate
