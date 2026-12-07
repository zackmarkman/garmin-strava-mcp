"""Calendar-day helpers. Every tool reports dates as the user's local calendar day.

Rules, applied everywhere:
- "Today" is today in LOCAL_TIMEZONE (the server itself runs in UTC on Fly).
- A timestamp that carries its own UTC offset (Oura, Strava ``start_date_local``
  wall-clock strings) keeps its own wall-clock date: that is the day where the
  user actually was, including when travelling.
- A UTC timestamp (Oura heart-rate samples, Strava ``start_date``) is converted
  to LOCAL_TIMEZONE.
- Garmin ``*_TimestampLocal`` fields are epoch ms whose UTC reading already
  equals local wall-clock time: read them with a UTC conversion and never apply
  a time zone (see ``garmin_local_ms``).
- Sleep belongs to the day you wake up.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from . import config


def tz() -> ZoneInfo:
    return ZoneInfo(config.local_timezone())


def now() -> datetime:
    return datetime.now(tz())


def today() -> date:
    return now().date()


def parse_day(value: str | date | None, default: date | None = None) -> date:
    if value is None or value == "":
        return default or today()
    if isinstance(value, date):
        return value
    return date.fromisoformat(value[:10])


def day_range(start: date, end: date) -> list[date]:
    if end < start:
        raise ValueError("end date must not be before start date.")
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def window(
    start: str | None, end: str | None, default_days: int = 7, max_days: int = 366
) -> tuple[date, date]:
    """Inclusive local-day window. Defaults to the last ``default_days`` ending today."""
    end_d = parse_day(end)
    start_d = parse_day(start, end_d - timedelta(days=default_days - 1))
    if end_d < start_d:
        raise ValueError("end date must not be before start date.")
    if (end_d - start_d).days + 1 > max_days:
        raise ValueError(f"Use a range of at most {max_days} days.")
    return start_d, end_d


def includes_today(start: date, end: date) -> bool:
    return start <= today() <= end


def local_day_of(timestamp: str | None) -> str | None:
    """Local calendar day of an ISO timestamp, following the module rules."""
    if not timestamp:
        return None
    text = timestamp.replace("Z", "+00:00") if timestamp.endswith("Z") else timestamp
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return timestamp[:10]
    if parsed.tzinfo is None:
        return parsed.date().isoformat()
    if parsed.utcoffset() == timedelta(0):
        return parsed.astimezone(tz()).date().isoformat()
    return parsed.date().isoformat()


def utc_to_local_day(timestamp: str | None) -> str | None:
    """Day in LOCAL_TIMEZONE of a timestamp that is genuinely UTC."""
    if not timestamp:
        return None
    parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(tz()).date().isoformat()


def garmin_local_ms(ms: int | float | None) -> str | None:
    """Garmin *_TimestampLocal epoch ms → naive local ISO string (no tz conversion)."""
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, UTC).replace(tzinfo=None).isoformat(
        timespec="seconds"
    )
