"""Remembers which raw leads were already sent to the LLM, so reruns are cheap.

Only fingerprints and URLs are stored. The file lives under .lead-hunter/ and
is git-ignored.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path

from leadhunter.models import RawLead

SCHEMA = """
CREATE TABLE IF NOT EXISTS seen_leads (
    fingerprint TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    first_seen TEXT NOT NULL
);
"""


class SeenStore:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path)
        self._conn.executescript(SCHEMA)

    def unseen(self, leads: Iterable[RawLead]) -> list[RawLead]:
        out = []
        for lead in leads:
            row = self._conn.execute(
                "SELECT 1 FROM seen_leads WHERE fingerprint = ?", (lead.fingerprint,)
            ).fetchone()
            if row is None:
                out.append(lead)
        return out

    def mark_seen(self, leads: Iterable[RawLead]) -> None:
        now = datetime.now(UTC).isoformat()
        self._conn.executemany(
            "INSERT OR IGNORE INTO seen_leads (fingerprint, url, first_seen) VALUES (?, ?, ?)",
            [(lead.fingerprint, lead.url, now) for lead in leads],
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()
