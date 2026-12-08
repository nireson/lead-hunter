"""Remembers which raw leads were already sent to the LLM, so reruns are cheap.

Only fingerprints and URLs are stored. The file lives under .lead-hunter/ and
is git-ignored.

Entries are scoped to the search that read them: a hash of the profile, the
criteria and the model. Two configs that share a feed (say, a developer search
and an agency search both reading the HN hiring thread) each get to read every
post, and changing a config's profile or criteria makes it read posts afresh.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from leadhunter.models import RawLead

if TYPE_CHECKING:
    from leadhunter.config import AppConfig

SCHEMA = """
CREATE TABLE IF NOT EXISTS seen (
    scope TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    url TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    PRIMARY KEY (scope, fingerprint)
);
"""


def config_scope(config: AppConfig) -> str:
    """A short, stable id for 'this search': profile, criteria and model."""
    identity = {
        "profile": config.profile.model_dump(mode="json"),
        "criteria": config.criteria.model_dump(mode="json"),
        "model": config.llm.model,
    }
    blob = json.dumps(identity, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:12]


class SeenStore:
    def __init__(self, path: Path, scope: str = "default") -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.scope = scope
        self._conn = sqlite3.connect(path)
        self._conn.executescript(SCHEMA)

    def unseen(self, leads: Iterable[RawLead]) -> list[RawLead]:
        out = []
        for lead in leads:
            row = self._conn.execute(
                "SELECT 1 FROM seen WHERE scope = ? AND fingerprint = ?",
                (self.scope, lead.fingerprint),
            ).fetchone()
            if row is None:
                out.append(lead)
        return out

    def mark_seen(self, leads: Iterable[RawLead]) -> None:
        now = datetime.now(UTC).isoformat()
        self._conn.executemany(
            "INSERT OR IGNORE INTO seen (scope, fingerprint, url, first_seen) VALUES (?, ?, ?, ?)",
            [(self.scope, lead.fingerprint, lead.url, now) for lead in leads],
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()
