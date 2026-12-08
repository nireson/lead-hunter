from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from leadhunter.config import HttpSettings
from leadhunter.fixtures import FixtureTransport
from leadhunter.http import PoliteClient
from leadhunter.models import Lead, LeadType, RawLead, RemoteStatus

FIXTURES = Path(__file__).parent / "fixtures"
DEMO_DIR = Path(__file__).parent.parent / "src" / "leadhunter" / "demo_data"
NOW = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


class FakeClock:
    """Deterministic time for rate-limit tests: sleeping just advances the clock."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


def make_client(
    routes: dict[str, dict[str, Any]],
    *,
    clock: FakeClock | None = None,
    base_dir: Path = FIXTURES,
    **settings: Any,
) -> tuple[PoliteClient, FixtureTransport]:
    transport = FixtureTransport(routes, base_dir)
    clock = clock or FakeClock()
    http_settings = HttpSettings(**{"min_delay_seconds": 0, **settings})
    client = PoliteClient(http_settings, transport=transport, sleep=clock.sleep, clock=clock)
    return client, transport


def make_raw(url: str = "https://jobs.example.org/1", text: str = "A job", **kw: Any) -> RawLead:
    return RawLead(source=kw.pop("source", "Test"), source_type="rss", url=url, text=text, **kw)


def make_lead(**kw: Any) -> Lead:
    defaults: dict[str, Any] = {
        "title": "Reporter",
        "organization": "Example News",
        "lead_type": LeadType.FULLTIME,
        "url": "https://jobs.example.org/1",
        "remote": RemoteStatus.REMOTE,
        "confidence": 0.9,
    }
    defaults.update(kw)
    return Lead(**defaults)
