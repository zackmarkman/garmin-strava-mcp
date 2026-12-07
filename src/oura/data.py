"""Oura data shaped into compact per-day values plus summary statistics.

Field names are from Oura OpenAPI 1.43. Sleep belongs to ``day`` (the wake day).
Oura's ``lowest_heart_rate`` from the main sleep is the resting heart rate the
Oura app shows. Timestamps keep their own UTC offset.
"""

from __future__ import annotations

import statistics
from datetime import date, datetime, timedelta
from typing import Any

from .. import localtime
from . import client

SLEEP_MISSING = (
    "No Oura sleep recorded for {day} yet. Oura only syncs sleep after the Oura app is "
    "opened on the phone. Open the app, then ask again with refresh=true."
)


# ----- helpers -----------------------------------------------------------------


def main_sleep(periods: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The night's main sleep: a long_sleep if present, else the longest period."""
    candidates = [p for p in periods if p.get("type") not in ("deleted", "rest")]
    if not candidates:
        return None
    longs = [p for p in candidates if p.get("type") == "long_sleep"]
    return max(longs or candidates, key=lambda p: p.get("total_sleep_duration") or 0)


def stats(values: list[float | int | None]) -> dict[str, Any]:
    measured = [v for v in values if v is not None]
    if not measured:
        return {"n": 0, "mean": None, "min": None, "max": None, "sd": None}
    return {
        "n": len(measured),
        "mean": round(statistics.fmean(measured), 1),
        "min": min(measured),
        "max": max(measured),
        "sd": round(statistics.stdev(measured), 1) if len(measured) > 1 else None,
    }


def _min(seconds: Any) -> float | None:
    return round(seconds / 60) if isinstance(seconds, int | float) else None


def _shape_sleep(day: str, p: dict[str, Any] | None) -> dict[str, Any]:
    if not p:
        return {"date": day, "available": False}
    return {
        "date": day,
        "available": True,
        "type": p.get("type"),
        "bedtime_start": p.get("bedtime_start"),
        "bedtime_end": p.get("bedtime_end"),
        "total_sleep_min": _min(p.get("total_sleep_duration")),
        "deep_min": _min(p.get("deep_sleep_duration")),
        "light_min": _min(p.get("light_sleep_duration")),
        "rem_min": _min(p.get("rem_sleep_duration")),
        "awake_min": _min(p.get("awake_time")),
        "time_in_bed_min": _min(p.get("time_in_bed")),
        "efficiency": p.get("efficiency"),
        "latency_min": _min(p.get("latency")),
        "average_hrv_ms": p.get("average_hrv"),
        "average_hr": p.get("average_heart_rate"),
        "lowest_hr": p.get("lowest_heart_rate"),
        "average_breath": p.get("average_breath"),
    }


# ----- daily summary -----------------------------------------------------------


def daily_summary(date_: str | None = None) -> dict[str, Any]:
    day = localtime.parse_day(date_)
    iso = day.isoformat()
    readiness = (client.by_day("daily_readiness", day, day).get(iso) or [None])[0] or {}
    sleep_score = (client.by_day("daily_sleep", day, day).get(iso) or [None])[0] or {}
    activity = (client.by_day("daily_activity", day, day).get(iso) or [None])[0] or {}
    periods = client.by_day("sleep", day, day).get(iso) or []
    main = _shape_sleep(iso, main_sleep(periods))
    out: dict[str, Any] = {
        "date": iso,
        "readiness": {
            "score": readiness.get("score"),
            "temperature_deviation_c": readiness.get("temperature_deviation"),
            "temperature_trend_deviation_c": readiness.get("temperature_trend_deviation"),
            "contributors": readiness.get("contributors"),
        },
        "sleep": {
            "score": sleep_score.get("score"),
            "contributors": sleep_score.get("contributors"),
            **{k: main.get(k) for k in ("total_sleep_min", "average_hrv_ms", "lowest_hr",
                                        "bedtime_start", "bedtime_end")},
        },
        "activity": {
            "score": activity.get("score"),
            "steps": activity.get("steps"),
            "active_calories": activity.get("active_calories"),
            "total_calories": activity.get("total_calories"),
            "high_activity_min": _min(activity.get("high_activity_time")),
            "medium_activity_min": _min(activity.get("medium_activity_time")),
            "low_activity_min": _min(activity.get("low_activity_time")),
            "sedentary_min": _min(activity.get("sedentary_time")),
            "non_wear_min": _min(activity.get("non_wear_time")),
            "note": "Today's activity is still accumulating." if day == localtime.today()
            else None,
        },
    }
    if not main["available"]:
        out["sleep_note"] = SLEEP_MISSING.format(day=iso)
    return out


def sleep_detail(date_: str | None = None) -> dict[str, Any]:
    day = localtime.parse_day(date_)
    iso = day.isoformat()
    periods = client.by_day("sleep", day, day).get(iso) or []
    main = main_sleep(periods)
    out = _shape_sleep(iso, main)
    out["date_rule"] = "Sleep is assigned to the day you woke up."
    out["naps"] = [
        {"type": p.get("type"), "start": p.get("bedtime_start"),
         "total_sleep_min": _min(p.get("total_sleep_duration"))}
        for p in periods
        if p is not main and p.get("type") not in ("deleted", "rest")
    ]
    if not main:
        out["note"] = SLEEP_MISSING.format(day=iso)
    return out


# ----- HRV / resting HR trend ------------------------------------------------------


def nightly_series(start: date, end: date) -> list[dict[str, Any]]:
    grouped = client.by_day("sleep", start, end)
    rows = []
    for day in localtime.day_range(start, end):
        main = main_sleep(grouped.get(day.isoformat()) or [])
        rows.append(
            {
                "date": day.isoformat(),
                "hrv_ms": main.get("average_hrv") if main else None,
                "rhr": main.get("lowest_heart_rate") if main else None,
                "sleep_min": _min(main.get("total_sleep_duration")) if main else None,
            }
        )
    return rows


def hrv_rhr_trend(start: str | None = None, end: str | None = None) -> dict[str, Any]:
    start_d, end_d = localtime.window(start, end, default_days=28, max_days=180)
    rows = nightly_series(start_d, end_d)
    half = len(rows) // 2
    first, second = rows[:half], rows[half:]

    def delta(key: str) -> float | None:
        a = stats([r[key] for r in first])["mean"]
        b = stats([r[key] for r in second])["mean"]
        return round(b - a, 1) if a is not None and b is not None else None

    out = {
        "start": start_d.isoformat(),
        "end": end_d.isoformat(),
        "nights": rows,
        "hrv_ms": {
            **stats([r["hrv_ms"] for r in rows]),
            "second_half_minus_first": delta("hrv_ms"),
        },
        "resting_hr": {**stats([r["rhr"] for r in rows]), "second_half_minus_first": delta("rhr")},
        "note": "Oura overnight average HRV (ms) and lowest sleeping heart rate. Compare only "
        "with Oura's own history; never with Garmin HRV values.",
    }
    if rows and rows[-1]["hrv_ms"] is None and end_d == localtime.today():
        out["sleep_note"] = SLEEP_MISSING.format(day=end_d.isoformat())
    return out


def baseline(day: date, nights: int = 28) -> dict[str, Any]:
    """Last night versus the previous ``nights`` nights (the day itself excluded)."""
    rows = nightly_series(day - timedelta(days=nights), day)
    last, history = rows[-1], rows[:-1]
    return {
        "date": day.isoformat(),
        "hrv_ms": last["hrv_ms"],
        "hrv_baseline": stats([r["hrv_ms"] for r in history]),
        "rhr": last["rhr"],
        "rhr_baseline": stats([r["rhr"] for r in history]),
        "sleep_missing": last["hrv_ms"] is None and last["rhr"] is None,
    }


# ----- heart rate over a time range -------------------------------------------------


def heart_rate(start_datetime: str, end_datetime: str, bucket_minutes: int = 60) -> dict[str, Any]:
    start = datetime.fromisoformat(start_datetime)
    end = datetime.fromisoformat(end_datetime)
    if start.tzinfo is None:
        start = start.replace(tzinfo=localtime.tz())
    if end.tzinfo is None:
        end = end.replace(tzinfo=localtime.tz())
    if end <= start or end - start > timedelta(days=7):
        raise ValueError("Use an end after start and a range of at most 7 days.")
    if not 5 <= bucket_minutes <= 1440:
        raise ValueError("bucket_minutes must be 5..1440.")
    samples = client.collection(
        "/v2/usercollection/heartrate",
        {"start_datetime": start.isoformat(), "end_datetime": end.isoformat()},
    )
    buckets: dict[str, list[int]] = {}
    sources: dict[str, int] = {}
    for s in samples:
        ts = datetime.fromisoformat(s["timestamp"].replace("Z", "+00:00")).astimezone(start.tzinfo)
        floored = ts - timedelta(minutes=(ts.hour * 60 + ts.minute) % bucket_minutes,
                                 seconds=ts.second, microseconds=ts.microsecond)
        buckets.setdefault(floored.isoformat(timespec="minutes"), []).append(s["bpm"])
        sources[s.get("source", "unknown")] = sources.get(s.get("source", "unknown"), 0) + 1
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "bucket_minutes": bucket_minutes,
        "buckets": [
            {"start": k, "avg": round(statistics.fmean(v)), "min": min(v), "max": max(v),
             "n": len(v)}
            for k, v in sorted(buckets.items())
        ],
        "summary": stats([s["bpm"] for s in samples]),
        "sample_sources": sources,
    }


# ----- simple daily collections ------------------------------------------------------


def _daily(endpoint: str, start: str | None, end: str | None, shape, default_days: int = 30):
    start_d, end_d = localtime.window(start, end, default_days=default_days)
    grouped = client.by_day(endpoint, start_d, end_d)
    days = []
    for day in localtime.day_range(start_d, end_d):
        doc = (grouped.get(day.isoformat()) or [None])[-1]
        if doc:
            days.append({"date": day.isoformat(), **shape(doc)})
    return start_d, end_d, days


def resilience(start: str | None = None, end: str | None = None) -> dict[str, Any]:
    s, e, days = _daily("daily_resilience", start, end,
                        lambda d: {"level": d.get("level"), **(d.get("contributors") or {})})
    return {"start": str(s), "end": str(e), "days": days}


def spo2(start: str | None = None, end: str | None = None) -> dict[str, Any]:
    s, e, days = _daily("daily_spo2", start, end, lambda d: {
        "spo2_avg_pct": (d.get("spo2_percentage") or {}).get("average"),
        "breathing_disturbance_index": d.get("breathing_disturbance_index"),
    })
    return {"start": str(s), "end": str(e), "days": days,
            "summary": stats([d["spo2_avg_pct"] for d in days])}


def vo2_max(start: str | None = None, end: str | None = None) -> dict[str, Any]:
    s, e, days = _daily("vO2_max", start, end, lambda d: {"vo2_max": d.get("vo2_max")}, 180)
    return {"start": str(s), "end": str(e), "days": days,
            "note": "Cross-check only. Garmin VO2 max is the training reference."}


def cardiovascular_age(start: str | None = None, end: str | None = None) -> dict[str, Any]:
    s, e, days = _daily("daily_cardiovascular_age", start, end, lambda d: {
        "vascular_age": d.get("vascular_age"),
        "pulse_wave_velocity_m_s": d.get("pulse_wave_velocity"),
    }, 90)
    return {"start": str(s), "end": str(e), "days": days, "note": "Cross-check only."}


def tags(start: str | None = None, end: str | None = None) -> dict[str, Any]:
    start_d, end_d = localtime.window(start, end, default_days=30)
    grouped = client.by_day("enhanced_tag", start_d, end_d)
    items = [
        {
            "day": t.get("start_day"),
            "tag": t.get("custom_name") or t.get("tag_type_code"),
            "start": t.get("start_time"),
            "end": t.get("end_time"),
            "comment": t.get("comment"),
        }
        for day in sorted(grouped)
        for t in grouped[day]
    ]
    return {"start": str(start_d), "end": str(end_d), "tags": items}


def workouts(start: date, end: date) -> list[dict[str, Any]]:
    """Raw Oura workouts. Only combined.unrecorded_workouts should surface these."""
    grouped = client.by_day("workout", start, end)
    return [
        {
            "day": w.get("day"),
            "activity": w.get("activity"),
            "start": w.get("start_datetime"),
            "end": w.get("end_datetime"),
            "intensity": w.get("intensity"),
            "source": w.get("source"),
            "distance_m": w.get("distance"),
            "calories": w.get("calories"),
        }
        for day in sorted(grouped)
        for w in grouped[day]
    ]
