"""collect -> prefilter -> skip seen -> extract (LLM) -> filter -> validate -> dedupe -> export"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from leadhunter import filters
from leadhunter.config import AppConfig
from leadhunter.export import write_workbook
from leadhunter.extract import Extractor
from leadhunter.http import PoliteClient
from leadhunter.models import Lead, RawLead, RunSummary
from leadhunter.sources import collect_from
from leadhunter.state import SeenStore
from leadhunter.validate import validate_leads

logger = logging.getLogger(__name__)


@dataclass
class RunOptions:
    output_path: Path | None = None
    validate_links: bool = True
    collect_only: bool = False
    now: datetime | None = None
    seen_store: SeenStore | None = None


@dataclass
class RunResult:
    summary: RunSummary
    leads: list[Lead] = field(default_factory=list)
    raw_leads: list[RawLead] = field(default_factory=list)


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

    # 1. Collect from every enabled source concurrently. The client spaces out
    #    requests to the same host, so concurrency here is polite.
    results = await asyncio.gather(
        *(collect_from(source, client, cutoff) for source in config.enabled_sources)
    )
    raw: list[RawLead] = []
    for result in results:
        raw.extend(result.leads)
        summary.by_source[result.source] = len(result.leads)
        summary.errors.extend(result.errors)
    summary.raw_leads = len(raw)

    # 2. Cheap filters before spending tokens.
    candidates = filters.prefilter(filters.dedupe_raw(raw), config.criteria, cutoff)
    summary.after_prefilter = len(candidates)
    if opts.seen_store is not None:
        candidates = opts.seen_store.unseen(candidates)
    summary.after_seen_filter = len(candidates)

    if opts.collect_only or extractor is None or not candidates:
        summary.finished_at = datetime.now(UTC)
        return RunResult(summary=summary, raw_leads=candidates)

    # 3. Structured extraction with the LLM.
    extracted = await extractor.extract(candidates)
    for lead in extracted:
        lead.found_on = now.date()
    summary.extracted = len(extracted)
    summary.llm_input_tokens = extractor.input_tokens
    summary.llm_output_tokens = extractor.output_tokens
    if opts.seen_store is not None:
        opts.seen_store.mark_seen(candidates)

    # 4. Apply the user's criteria in code.
    kept: list[Lead] = []
    for lead in extracted:
        ok, reason = filters.meets_criteria(lead, config.criteria)
        if ok:
            kept.append(lead)
        else:
            logger.debug("Dropped %r (%s): %s", lead.title, lead.organization, reason)
    summary.after_criteria = len(kept)

    # 5. Dedupe first so we don't check the same link twice, then check links.
    kept = filters.dedupe_leads(kept)
    summary.after_dedupe = len(kept)
    if opts.validate_links and config.validation.enabled:
        kept = await validate_leads(kept, client, config.validation)
    summary.after_validation = len(kept)

    # 6. Export.
    if kept:
        path = opts.output_path or config.output.resolve(now.date())
        write_workbook(kept, path, title=config.profile.name, generated=now.date())
        summary.output_path = str(path)

    summary.finished_at = datetime.now(UTC)
    return RunResult(summary=summary, leads=kept, raw_leads=candidates)
