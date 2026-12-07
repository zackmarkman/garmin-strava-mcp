"""Garmin data via the official Personal API: daily summary, sleep, HRV, Body Battery,
stress, heart rate, VO2 max, activities and FIT downloads.

The Personal API paths are the same Garmin Connect services the unofficial client
calls, so responses are parsed with the field names those services use. Parsers
are tolerant: an absent field stays ``None`` and is never turned into zero.
"""

from __future__ import annotations

import base64
import hashlib
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any

from .. import localtime
from . import personal

STRESS_CHUNK_DAYS = 7  # stress returns 400 for windows over ~28 days; stay well under
ACTIVITY_PAGE = 100
ACTIVITY_MAX_PAGES = 10


# ----- small helpers --------------------------------------------------------


def pick(data: Any, *keys: str) -> Any:
    """First non-None value among keys (supports dotted paths)."""
    if not isinstance(data, dict):
        return None
    for key in keys:
        value: Any = data
        for part in key.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        if value is not None:
            return value
    return None


def _minutes(seconds: Any) -> float | None:
    return round(seconds / 60, 1) if isinstance(seconds, int | float) else None


def latest(
    fetch: Callable[[date], dict[str, Any]],
    populated: Callable[[dict[str, Any]], bool],
    requested: str | None,
    lookback_days: int = 6,
) -> dict[str, Any]:
    """Explicit-staleness wrapper for date-based tools.

    If the caller names a date we return exactly that date, populated or not. If
    not, we start at local today and walk back at most ``lookback_days``,
    reporting ``data_date`` and ``stale`` so nothing older is ever passed off as
    today's reading.
    """
    today = localtime.today()
    if requested:
        day = localtime.parse_day(requested)
        shaped = fetch(day)
        has = populated(shaped)
        return {
            **shaped,
            "requested_date": day.isoformat(),
            "data_date": day.isoformat() if has else None,
            "stale": False,
            "available": has,
        }
    shaped: dict[str, Any] = {}
    for back in range(lookback_days + 1):
        day = today - timedelta(days=back)
        shaped = fetch(day)
        if populated(shaped):
            return {
                **shaped,
                "requested_date": today.isoformat(),
                "data_date": day.isoformat(),
                "stale": back > 0,
                "stale_days": back,
                "available": True,
                **(
                    {"note": f"No data for today yet; showing {day.isoformat()} ({back} d old)."}
                    if back
                    else {}
                ),
            }
    return {
        **shaped,
        "requested_date": today.isoformat(),
        "data_date": None,
        "stale": True,
        "available": False,
        "note": f"No data in the last {lookback_days + 1} days. Has the watch synced?",
    }


# ----- daily summary --------------------------------------------------------


def _shape_daily(day: date, row: dict[str, Any] | None) -> dict[str, Any]:
    """Personal API daily summaries nest fields by group (verified live, Dec 2026)."""
    row = row or {}
    return {
        "date": day.isoformat(),
        "steps": pick(row, "movement.steps.value"),
        "step_goal": pick(row, "movement.steps.goal"),
        "distance_m": pick(row, "movement.steps.distanceInMeters"),
        "floors_climbed": pick(row, "movement.floorsAscended.value"),
        "calories_total": pick(row, "calories.burnedTotal"),
        "calories_active": pick(row, "calories.burnedActive"),
        "intensity_minutes_moderate": pick(row, "intensityMinutes.moderate"),
        "intensity_minutes_vigorous": pick(row, "intensityMinutes.vigorous"),
        "resting_hr": pick(row, "heartRate.restingValue"),
        "min_hr": pick(row, "heartRate.minValue"),
        "max_hr": pick(row, "heartRate.maxValue"),
        "avg_stress": pick(row, "stress.avgLevel"),
        "body_battery_high": pick(row, "bodyBattery.maxValue"),
        "body_battery_low": pick(row, "bodyBattery.minValue"),
        "respiration_avg": pick(row, "respiration.avgValue"),
        "spo2_avg": pick(row, "pulseOx.avgValue"),
    }


def _rows(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, dict):
        payload = payload.get("data") or payload.get("values") or [payload]
    return [r for r in payload or [] if isinstance(r, dict)]


def daily_summary(date_: str | None = None) -> dict[str, Any]:
    def fetch(day: date) -> dict[str, Any]:
        with personal.session() as s:
            payload = s.get(
                "/usersummary-service/v2/dailysummaries",
                {"startDate": day.isoformat(), "endDate": day.isoformat()},
            )
        rows = _rows(payload)
        return _shape_daily(day, rows[0] if rows else None)

    with personal.session():  # one key swap for the whole lookup
        return latest(fetch, lambda d: d["steps"] is not None, date_)


# ----- sleep ----------------------------------------------------------------


def _shape_sleep(day: date, payload: Any) -> dict[str, Any]:
    dto = pick(payload, "dailySleepDTO") or (payload if isinstance(payload, dict) else {})
    return {
        "date": day.isoformat(),
        "note_date": "Garmin assigns sleep to the morning you wake up.",
        "sleep_score": pick(dto, "sleepScores.overall.value"),
        "duration_s": pick(dto, "sleepTimeSeconds"),
        "deep_s": pick(dto, "deepSleepSeconds"),
        "light_s": pick(dto, "lightSleepSeconds"),
        "rem_s": pick(dto, "remSleepSeconds"),
        "awake_s": pick(dto, "awakeSleepSeconds"),
        "start_local": localtime.garmin_local_ms(pick(dto, "sleepStartTimestampLocal")),
        "end_local": localtime.garmin_local_ms(pick(dto, "sleepEndTimestampLocal")),
        "avg_overnight_hrv_ms": pick(payload, "avgOvernightHrv"),
        "resting_hr": pick(payload, "restingHeartRate"),
    }


def sleep(date_: str | None = None) -> dict[str, Any]:
    def fetch(day: date) -> dict[str, Any]:
        with personal.session() as s:
            payload = s.get("/sleep-service/sleep/dailySleep", {"date": day.isoformat()})
        return _shape_sleep(day, payload)

    with personal.session():  # one key swap for the whole lookup
        return latest(fetch, lambda d: d["duration_s"] is not None, date_)


# ----- HRV ------------------------------------------------------------------


def _shape_hrv(day: date, payload: Any) -> dict[str, Any]:
    summary = pick(payload, "hrvSummary") or {}
    return {
        "date": day.isoformat(),
        "status": pick(summary, "status"),
        "last_night_avg_ms": pick(summary, "lastNightAvg"),
        "last_night_5min_high_ms": pick(summary, "lastNight5MinHigh"),
        "weekly_avg_ms": pick(summary, "weeklyAvg"),
        "baseline_low_upper_ms": pick(summary, "baseline.lowUpper"),
        "baseline_balanced_low_ms": pick(summary, "baseline.balancedLow"),
        "baseline_balanced_upper_ms": pick(summary, "baseline.balancedUpper"),
        "feedback": pick(summary, "feedbackPhrase"),
        "note": "Garmin HRV Status feeds Garmin Training Readiness. Compare it only with "
        "its own baseline, never with Oura HRV values.",
    }


def hrv(date_: str | None = None) -> dict[str, Any]:
    def fetch(day: date) -> dict[str, Any]:
        with personal.session() as s:
            payload = s.get(f"/hrv-service/hrv/{day.isoformat()}")
        return _shape_hrv(day, payload)

    with personal.session():  # one key swap for the whole lookup
        return latest(fetch, lambda d: d["status"] is not None, date_)


# ----- Body Battery -----------------------------------------------------------


def body_battery(days: int = 1) -> dict[str, Any]:
    days = max(1, min(days, 28))
    end = localtime.today()
    start = end - timedelta(days=days - 1)
    with personal.session() as s:
        payload = s.get(
            "/wellness-service/wellness/bodyBattery/reports/daily",
            {"startDate": start.isoformat(), "endDate": end.isoformat()},
        )
    by_day = {pick(r, "date", "calendarDate"): r for r in _rows(payload)}
    out = []
    for day in localtime.day_range(start, end):
        r = by_day.get(day.isoformat()) or {}
        levels = _body_battery_levels(r)
        out.append(
            {
                "date": day.isoformat(),
                "charged": pick(r, "charged"),
                "drained": pick(r, "drained"),
                "high": max(levels) if levels else pick(r, "max", "bodyBatteryHighestValue"),
                "low": min(levels) if levels else pick(r, "min", "bodyBatteryLowestValue"),
            }
        )
    return {"days": out, "missing_days": [d["date"] for d in out if d["charged"] is None]}


def _body_battery_levels(report: dict[str, Any]) -> list[int]:
    """Levels from bodyBatteryValuesArray, locating the column via its descriptor list."""
    descriptors = pick(report, "bodyBatteryValueDescriptorDTOList") or []
    index = next(
        (d.get("bodyBatteryValueDescriptorIndex", d.get("index")) for d in descriptors
         if "level" in str(d.get("bodyBatteryValueDescriptorKey", d.get("key", ""))).lower()),
        1,
    )
    return [
        row[index] for row in pick(report, "bodyBatteryValuesArray") or []
        if isinstance(row, list) and len(row) > index and isinstance(row[index], int | float)
    ]


# ----- stress -----------------------------------------------------------------


def stress(start: str | None = None, end: str | None = None) -> dict[str, Any]:
    start_d, end_d = localtime.window(start, end, default_days=1, max_days=92)
    rows: dict[str, dict[str, Any]] = {}
    with personal.session() as s:
        chunk_start = start_d
        while chunk_start <= end_d:
            chunk_end = min(end_d, chunk_start + timedelta(days=STRESS_CHUNK_DAYS - 1))
            payload = s.get(
                f"/usersummary-service/stats/stress/daily/{chunk_start}/{chunk_end}"
            )
            for r in _rows(payload):
                day = pick(r, "calendarDate", "date")
                if day:
                    rows[str(day)[:10]] = r
            chunk_start = chunk_end + timedelta(days=1)
    days = []
    for day in localtime.day_range(start_d, end_d):
        r = rows.get(day.isoformat()) or {}
        values = pick(r, "values") or r
        days.append(
            {
                "date": day.isoformat(),
                "avg_stress": pick(values, "overallStressLevel", "avgStressLevel"),
                "max_stress": pick(values, "maxStressLevel"),
                "rest_min": _minutes(pick(values, "restStressDuration")),
                "high_stress_min": _minutes(pick(values, "highStressDuration")),
            }
        )
    measured = [d["avg_stress"] for d in days if d["avg_stress"] is not None]
    return {
        "days": days,
        "summary": {
            "mean_avg_stress": round(sum(measured) / len(measured), 1) if measured else None,
            "days_measured": len(measured),
        },
    }


# ----- heart rate ---------------------------------------------------------------


def heart_rate(date_: str | None = None) -> dict[str, Any]:
    day = localtime.parse_day(date_)
    with personal.session() as s:
        payload = s.get("/wellness-service/wellness/dailyHeartRate", {"date": day.isoformat()})
    values = [v for v in pick(payload, "heartRateValues") or [] if v and v[1] is not None]
    samples = [bpm for _, bpm in values]
    hourly: dict[str, list[int]] = {}
    for ts, bpm in values:
        # heartRateValues timestamps are real UTC epoch ms (unlike *_TimestampLocal).
        hour = datetime.fromtimestamp(ts / 1000, localtime.tz()).strftime("%H")
        hourly.setdefault(hour, []).append(bpm)
    return {
        "date": day.isoformat(),
        "resting_hr": pick(payload, "restingHeartRate"),
        "min_hr": pick(payload, "minHeartRate") or (min(samples) if samples else None),
        "max_hr": pick(payload, "maxHeartRate") or (max(samples) if samples else None),
        "seven_day_avg_resting_hr": pick(payload, "lastSevenDaysAvgRestingHeartRate"),
        "hourly": [
            {"hour": h, "avg": round(sum(v) / len(v)), "min": min(v), "max": max(v)}
            for h, v in sorted(hourly.items())
        ],
        "note": "Daytime heart rate and resting trends are Oura-owned; use this for "
        "Garmin-specific checks.",
    }


# ----- VO2 max --------------------------------------------------------------------


def _vo2_row(r: dict[str, Any]) -> dict[str, Any]:
    generic = pick(r, "generic") or {}
    cycling = pick(r, "cycling") or {}
    return {
        "date": str(pick(generic, "calendarDate") or pick(r, "calendarDate") or "")[:10] or None,
        "run_vo2_max": pick(generic, "vo2MaxPreciseValue", "vo2MaxValue"),
        "bike_vo2_max": pick(cycling, "vo2MaxPreciseValue", "vo2MaxValue"),
        "fitness_age": pick(generic, "fitnessAge"),
    }


def vo2_max_history(start: date, end: date) -> list[dict[str, Any]]:
    with personal.session() as s:
        payload = s.get(f"/metrics-service/metrics/maxmet/daily/{start}/{end}")
    rows = [_vo2_row(r) for r in _rows(payload)]
    return sorted(
        (r for r in rows if r["date"] and (r["run_vo2_max"] or r["bike_vo2_max"])),
        key=lambda r: r["date"],
    )


def vo2_max(date_: str | None = None) -> dict[str, Any]:
    def fetch(day: date) -> dict[str, Any]:
        rows = [r for r in vo2_max_history(day, day) if r["date"] == day.isoformat()]
        return rows[0] if rows else {"date": day.isoformat(), "run_vo2_max": None,
                                     "bike_vo2_max": None, "fitness_age": None}

    # VO2 max only changes after qualifying activities, so look back further.
    with personal.session():
        return latest(fetch, lambda d: bool(d["run_vo2_max"] or d["bike_vo2_max"]), date_, 30)


# ----- activities ---------------------------------------------------------------


ZONES = ("hrTimeInZone_1", "hrTimeInZone_2", "hrTimeInZone_3", "hrTimeInZone_4", "hrTimeInZone_5")


def summarize_activity(a: dict[str, Any]) -> dict[str, Any]:
    """Compact activity summary. Reads summaryDTO for detail payloads (the October
    zero-distance bug read top-level fields that only list responses have)."""
    s = pick(a, "summaryDTO") or a
    distance = pick(s, "distance")
    moving = pick(s, "movingDuration", "duration")
    zones = [pick(s, z) if pick(s, z) is not None else pick(a, z) for z in ZONES]
    return {
        "id": pick(a, "activityId"),
        "name": pick(a, "activityName"),
        "type": pick(a, "activityType.typeKey", "activityTypeDTO.typeKey"),
        "start_local": pick(s, "startTimeLocal") or pick(a, "startTimeLocal"),
        "start_utc": pick(s, "startTimeGMT") or pick(a, "startTimeGMT"),
        "distance_m": round(distance, 1) if distance is not None else None,
        "duration_s": pick(s, "duration"),
        "moving_s": moving,
        "pace_s_per_km": round(moving * 1000 / distance, 1) if distance and moving else None,
        "elevation_gain_m": pick(s, "elevationGain"),
        "avg_hr": pick(s, "averageHR"),
        "max_hr": pick(s, "maxHR"),
        "hr_zone_minutes": [_minutes(z) for z in zones] if any(z is not None for z in zones)
        else None,
        "aerobic_te": pick(s, "trainingEffect", "aerobicTrainingEffect"),
        "anaerobic_te": pick(s, "anaerobicTrainingEffect"),
        "te_label": pick(s, "trainingEffectLabel") or pick(a, "trainingEffectLabel"),
        "training_load": pick(s, "activityTrainingLoad") or pick(a, "activityTrainingLoad"),
        "running_dynamics": {
            "cadence_spm": pick(s, "averageRunCadence", "averageRunningCadenceInStepsPerMinute"),
            "stride_m": _cm_to_m(pick(s, "strideLength", "avgStrideLength")),
            "ground_contact_ms": pick(s, "groundContactTime", "avgGroundContactTime"),
            "vertical_oscillation_cm": pick(s, "verticalOscillation", "avgVerticalOscillation"),
            "vertical_ratio_pct": pick(s, "verticalRatio", "avgVerticalRatio"),
            "power_w": pick(s, "averagePower", "avgPower"),
        },
    }


def _cm_to_m(value: Any) -> float | None:
    return round(value / 100, 2) if isinstance(value, int | float) else None


def activities(
    start: str | None = None, end: str | None = None, offset: int = 0, limit: int = 20
) -> dict[str, Any]:
    """Activities in an inclusive local-date window, paged with offset/next_offset."""
    if offset < 0 or not 1 <= limit <= 100:
        raise ValueError("offset >= 0; limit must be 1..100.")
    rows, complete = activity_window(*localtime.window(start, end, default_days=30))
    page = rows[offset : offset + limit]
    return {
        "complete": complete,
        "matching_count": len(rows),
        "offset": offset,
        "next_offset": offset + limit if offset + limit < len(rows) else None,
        "activities": page,
        "note": "Splits, laps and streams come from Strava (metric splits); use "
        "activity_pairs to find the Strava copy.",
    }


def activity_window(start: date, end: date) -> tuple[list[dict[str, Any]], bool]:
    rows: list[dict[str, Any]] = []
    complete = False
    with personal.session() as s:
        for page in range(ACTIVITY_MAX_PAGES):
            batch = s.get(
                "/activitylist-service/activities/search/activities",
                {
                    "start": page * ACTIVITY_PAGE,
                    "limit": ACTIVITY_PAGE,
                    "startDate": start.isoformat(),
                    "endDate": end.isoformat(),
                },
            )
            batch = batch if isinstance(batch, list) else _rows(batch)
            rows.extend(summarize_activity(a) for a in batch)
            if len(batch) < ACTIVITY_PAGE:
                complete = True
                break
    return rows, complete


def latest_activity() -> dict[str, Any] | None:
    with personal.session() as s:
        batch = s.get(
            "/activitylist-service/activities/search/activities", {"start": 0, "limit": 1}
        )
    batch = batch if isinstance(batch, list) else _rows(batch)
    return summarize_activity(batch[0]) if batch else None


def activity_details(activity_id: int) -> dict[str, Any]:
    if activity_id <= 0:
        raise ValueError("activity_id must be positive.")
    with personal.session() as s:
        payload = s.get(f"/activity-service/activity/{activity_id}")
    out = summarize_activity(payload or {})
    out["units"] = (
        "distance/elevation metres, durations seconds, pace s/km, zone minutes. For "
        "per-km splits and recorded laps use strava_activity_details on the paired activity."
    )
    return out


def activity_fit(activity_id: int, include_data: bool = False) -> dict[str, Any]:
    """Original FIT file (zipped). Data is base64 and only returned when asked and small."""
    if activity_id <= 0:
        raise ValueError("activity_id must be positive.")
    with personal.session() as s:
        content = s.get_bytes(f"/download-service/files/activity/{activity_id}")
    result: dict[str, Any] = {
        "activity_id": activity_id,
        "format": "zip containing the original FIT file",
        "size_bytes": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
    }
    if include_data:
        if len(content) > 512_000:
            result["note"] = "Over 512 KB; data omitted to keep the response small."
        else:
            result["base64"] = base64.b64encode(content).decode()
    return result
