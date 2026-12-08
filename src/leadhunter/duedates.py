"""Due dates from structured sources, checked in code before the model runs.

Bid and grant sources give a due date as a field, not prose: SAM.gov's
``ResponseDeadLine``, NYC City Record's ``due_date``, LA RAMP's ``closedate``,
Grants.gov's ``closeDate``. Those are trusted over anything the model reads,
and an item already past them never reaches the model. Real extracts are full
of them: on 2026-12-08, 1,143 of 2,088 "Active" contractor notices in the
SAM.gov extract had a response date that had already passed.

Two kinds of date are not real deadlines:

* placeholders far in the future (Grants.gov uses 01/01/2099 for "no fixed
  close date"), which mean open-ended;
* forecasts announced years ago that never opened, which are stale.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from leadhunter.models import RawLead

# Any due date in or after this year is a placeholder, not a deadline.
SENTINEL_YEAR = 2090


def is_sentinel(value: date | None) -> bool:
    return value is not None and value.year >= SENTINEL_YEAR


def parse_iso(value: object, zone: str | None = None) -> datetime | None:
    """Parse '2026-12-21T13:00:00-08:00' or a floating '2026-12-11T22:00:00.000'.

    A timestamp with no offset is read in ``zone`` (the publisher's local time), or
    UTC when no zone is given.
    """
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            parsed = datetime.fromisoformat(text[:10])
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ZoneInfo(zone) if zone else UTC)
    return parsed


def set_due(lead: RawLead, when: datetime | date | None, *, local_zone: str | None = None) -> None:
    """Record a source's due date on ``lead``, treating placeholders as open-ended."""
    if when is None:
        return
    if isinstance(when, datetime):
        local = when.astimezone(ZoneInfo(local_zone)) if local_zone else when
        day = local.date()
        if is_sentinel(day):
            lead.open_ended = True
            return
        lead.due_date = day
        lead.due_at = when
    else:
        if is_sentinel(when):
            lead.open_ended = True
            return
        lead.due_date = when


def closed_reason(lead: RawLead, now: datetime) -> str | None:
    """Why ``lead`` is past its source due date, or None if it is still open."""
    if lead.due_date is None:
        return None
    if lead.due_at is not None:
        if lead.due_at < now:
            local = lead.due_at.strftime("%H:%M")
            return f"closed {lead.due_date.isoformat()} {local}, per source"
        return None
    if lead.due_date < now.date():
        return f"closed {lead.due_date.isoformat()}, per source"
    return None


def stale_forecast_reason(lead: RawLead, now: datetime, max_age_days: int) -> str | None:
    """A forecast announced long ago with no close date: it never opened."""
    if not lead.forecast or lead.due_date is not None or lead.published_at is None:
        return None
    if lead.published_at < now - timedelta(days=max_age_days):
        return (
            f"stale forecast: announced {lead.published_at.date().isoformat()} and never "
            "opened (no close date)"
        )
    return None


def days_left(deadline: date | None, today: date) -> int | None:
    return None if deadline is None else (deadline - today).days
