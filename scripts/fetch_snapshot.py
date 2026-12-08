"""Download a dated snapshot of the public sources that example configs read.

    uv run python scripts/fetch_snapshot.py examples/site-contractor.yaml \
        examples/video-studio.yaml --out snapshots/2026-12-08

What it does:

1. Downloads SAM.gov's public Contract Opportunities extract (about 230 MB) into
   .lead-hunter/cache/, unless a copy from the last 20 hours is there or
   --sam-extract points at one. The full file stays out of git.
2. Runs each config's sources through lead-hunter's own collectors, with an HTTP
   transport that saves every response (Grants.gov, NYC and LA open data,
   robots.txt files). The polite client's robots and spacing rules apply.
3. Cuts the SAM.gov extract to the rows those configs' samgov sources match,
   posted in their lookback window, keeping only the columns the source reads.
4. Removes contact details before anything is written: contact fields are
   dropped from JSON replies and the CSV, and emails, phone numbers and marked
   contact names are scrubbed from all text (see src/leadhunter/scrub.py).
5. Writes routes.json (URL -> saved file) and snapshot.json (when, what, from
   where), so `lead-hunter run -c CONFIG --from-snapshot DIR` replays it offline.

Every source here is keyless and allows this use; see SOURCES.md.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import json
import re
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from leadhunter.config import SAMGOV_EXTRACT_URL, AppConfig, SamGovSource, load_config
from leadhunter.http import PoliteClient
from leadhunter.scrub import scrub_contacts
from leadhunter.sources import collect_from, samgov

SAM_COLUMNS = [
    "NoticeId", "Title", "Sol#", "Department/Ind.Agency", "Sub-Tier", "Office", "PostedDate",
    "Type", "BaseType", "ArchiveDate", "SetASide", "ResponseDeadLine", "NaicsCode",
    "ClassificationCode", "PopCity", "PopState", "PopCountry", "Active", "Link", "Description",
]  # fmt: skip
SAM_DESCRIPTION_CHARS = 6000
CONTACT_KEY = re.compile(r"contact|e-?mail|phone|fax", re.I)
SAM_CACHE = Path(".lead-hunter/cache/samgov-contract-opportunities.csv")


class RecordingTransport(httpx.AsyncBaseTransport):
    """Pass requests to the network and keep a scrubbed copy of every reply."""

    def __init__(self, out: Path) -> None:
        self.inner = httpx.AsyncHTTPTransport(retries=1)
        self.out = out
        self.routes: dict[str, dict[str, Any]] = {}

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await self.inner.handle_async_request(request)
        content = await response.aread()
        await response.aclose()
        ctype = response.headers.get("content-type", "application/octet-stream")
        saved = scrub_body(content, ctype)
        url = str(request.url)
        body = request.content.decode("utf-8", "replace")
        digest = hashlib.sha1(f"{url}\n{body}".encode()).hexdigest()[:12]
        host = urlsplit(url).netloc
        ext = ".json" if "json" in ctype else ".txt" if "text/plain" in ctype else ".html"
        name = f"http/{host}/{'robots' if url.endswith('/robots.txt') else digest}{ext}"
        (self.out / name).parent.mkdir(parents=True, exist_ok=True)
        (self.out / name).write_bytes(saved)
        route = {"file": name, "status": response.status_code, "content_type": ctype}
        if request.method == "POST":
            self.routes.setdefault(url, {"by_body": {}})["by_body"][body] = route
        else:
            self.routes[url] = route
            self.routes.setdefault(url.split("?", 1)[0], route)
        headers = {"content-type": ctype}
        return httpx.Response(response.status_code, headers=headers, content=saved)


def scrub_body(content: bytes, ctype: str) -> bytes:
    if "json" not in ctype:
        return scrub_contacts(content.decode("utf-8", "replace")).encode()
    try:
        data = json.loads(content)
    except ValueError:
        return scrub_contacts(content.decode("utf-8", "replace")).encode()
    return (json.dumps(scrub_json(data), indent=1, ensure_ascii=False) + "\n").encode()


def scrub_json(value: Any) -> Any:
    """Drop contact fields (agencyContactEmail, contact_phone, ...) and scrub all text."""
    if isinstance(value, dict):
        return {k: scrub_json(v) for k, v in value.items() if not CONTACT_KEY.search(k)}
    if isinstance(value, list):
        return [scrub_json(v) for v in value]
    if isinstance(value, str):
        return scrub_contacts(value)
    return value


async def get_sam_extract(path: Path | None, config: AppConfig) -> Path:
    if path is not None:
        return path
    if samgov._fresh(SAM_CACHE, 20):
        print(f"Using the SAM.gov extract cached at {SAM_CACHE}")
        return SAM_CACHE
    print("Downloading the SAM.gov Contract Opportunities extract (about 230 MB)...")
    async with PoliteClient(config.http) as client:
        size = await client.download(SAMGOV_EXTRACT_URL, SAM_CACHE)
    print(f"  {size / 1e6:.0f} MB -> {SAM_CACHE}")
    return SAM_CACHE


def cut_sam(raw: Path, sources: list[tuple[SamGovSource, datetime]], dest: Path) -> int:
    """Keep the rows any samgov source would read, without contact columns."""
    kept = 0
    dest.parent.mkdir(parents=True, exist_ok=True)
    with dest.open("w", newline="", encoding=samgov.ENCODING, errors="replace") as fh:
        writer = csv.DictWriter(fh, fieldnames=SAM_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for row in samgov.read_rows(raw):
            posted = samgov.posted_at(row)
            if not any(
                samgov.matches(row, src) and (posted is None or posted >= cutoff)
                for src, cutoff in sources
            ):
                continue
            row = {k: row.get(k, "") for k in SAM_COLUMNS}
            row["Description"] = scrub_contacts(row["Description"])[:SAM_DESCRIPTION_CHARS]
            writer.writerow(row)
            kept += 1
    return kept


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("configs", nargs="+", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--sam-extract", type=Path, help="Use this copy of the SAM.gov CSV.")
    args = parser.parse_args()

    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)
    now = datetime.now(UTC).replace(microsecond=0)
    configs = [(path, load_config(path)) for path in args.configs]
    transport = RecordingTransport(out)
    sam_sources: list[tuple[SamGovSource, datetime]] = []
    sam_raw: Path | None = None
    counts: dict[str, dict[str, int]] = {}

    for path, config in configs:
        cutoff = now - timedelta(days=config.criteria.lookback_days)
        for source in config.enabled_sources:
            if isinstance(source, SamGovSource):
                sam_raw = sam_raw or await get_sam_extract(args.sam_extract, config)
                sam_sources.append((source.model_copy(), cutoff))
                source.file = str(sam_raw)  # read the full file locally while recording
        async with PoliteClient(config.http, transport=transport) as client:
            results = [await collect_from(s, client, cutoff) for s in config.enabled_sources]
        counts[path.name] = {r.source: len(r.leads) for r in results}
        for r in results:
            print(
                f"{path.name}: {len(r.leads):>4}  {r.source}"
                + (f"  {r.errors}" if r.errors else "")
            )
            if r.errors:
                return 1

    routes = transport.routes
    if sam_raw is not None:
        cut = "http/samgov/contract-opportunities-cut.csv"
        rows = cut_sam(sam_raw, sam_sources, out / cut)
        routes[SAMGOV_EXTRACT_URL] = {"file": cut, "content_type": "text/csv"}
        print(f"SAM.gov extract cut to {rows} rows -> {out / cut}")

    (out / "routes.json").write_text(json.dumps(routes, indent=1, sort_keys=True) + "\n")
    manifest = {
        "name": out.name,
        "retrieved_at": now.isoformat(),
        "configs": [p.name for p, _ in configs],
        "items_per_source": counts,
        "note": "Public government data saved by scripts/fetch_snapshot.py. Contact fields "
        "removed and contact details scrubbed from text. The SAM.gov file is a cut of the "
        "full daily extract: only rows the configs' samgov sources match. See SOURCES.md.",
    }
    (out / "snapshot.json").write_text(json.dumps(manifest, indent=1) + "\n")
    print(f"Snapshot written to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
