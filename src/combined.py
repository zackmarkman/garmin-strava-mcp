"""Tools that join Garmin, Oura and Strava by local calendar day.

Each source is fetched independently; a failing source is reported under
``errors`` and the rest of the answer still comes back.
"""

from __future__ import annotations

import re
import statistics
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from typing import Any

from . import cache, localtime, rules
from .garmin import client as garmin_unofficial
from .garmin import official as garmin
from .oura import client as oura_client
from .oura import data as oura
from .strava import activities as strava

RUN_SPORTS = {"Run", "TrailRun", "VirtualRun"}
PAIR_START_TOLERANCE_S = 120
PAIR_DURATION_TOLERANCE = 0.05


def _try(name: str, fn: Callable[[], Any], errors: dict[str, str]) -> Any:
    try:
        return fn()
    except Exception as exc:  # noqa: BLE001 - one source failing must not sink the rest
        errors[name] = str(exc)
        return None


def _utc(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00").replace(" ", "T"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


# ----- Garmin ↔ Strava pairing ---------------------------------------------------------


def _garmin_id_from_external(external_id: str | None) -> int | None:
    # Garmin uploads to Strava carry external_id like "garmin_ping_123456789".
    match = re.search(r"garmin\w*?_(\d{6,})", external_id or "")
    return int(match.group(1)) if match else None


def pair(garmin_rows: list[dict], strava_rows: list[dict]) -> dict[str, Any]:
    pairs, used = [], set()
    by_external = {
        _garmin_id_from_external(s.get("external_id")): s for s in strava_rows
    }
    for g in garmin_rows:
        match, how = by_external.get(g["id"]), "garmin_activity_id"
        if match is None or match["id"] in used:
            match, how = None, "start_time_and_duration"
            g_start = _utc(g.get("start_utc"))
            for s in strava_rows:
                if s["id"] in used or g_start is None:
                    continue
                s_start = _utc(s.get("start_utc"))
                if s_start is None or abs((s_start - g_start).total_seconds()) > \
                        PAIR_START_TOLERANCE_S:
                    continue
                g_dur, s_dur = g.get("duration_s"), s.get("elapsed_time_s")
                if g_dur and s_dur and abs(g_dur - s_dur) > max(
                    PAIR_START_TOLERANCE_S, PAIR_DURATION_TOLERANCE * g_dur
                ):
                    continue
                match = s
                break
        if match is not None:
            used.add(match["id"])
            pairs.append({"matched_by": how, "garmin": g, "strava": match})
    paired_garmin = {p["garmin"]["id"] for p in pairs}
    return {
        "pairs": pairs,
        "garmin_only": [g for g in garmin_rows if g["id"] not in paired_garmin],
        "strava_only": [s for s in strava_rows if s["id"] not in used],
    }


def activity_pairs(start: str | None = None, end: str | None = None) -> dict[str, Any]:
    start_d, end_d = localtime.window(start, end, default_days=7, max_days=92)
    errors: dict[str, str] = {}
    g = _try("garmin", lambda: garmin.activity_window(start_d, end_d), errors) or ([], False)
    s = _try("strava", lambda: strava.history(str(start_d), str(end_d)), errors) or {}
    result = pair(g[0], s.get("activities", []))
    return {
        "start": str(start_d),
        "end": str(end_d),
        "complete": bool(g[1] and s.get("complete")),
        **result,
        "errors": errors,
        "note": "Garmin owns training effect, load and running dynamics; Strava owns splits, "
        "streams, segments and best efforts. Use the paired IDs to read each side.",
    }


# ----- Oura workouts, only when nothing else recorded the activity ------------------------


def unrecorded_workouts(start: date, end: date, strava_rows: list[dict]) -> list[dict]:
    """Oura workouts that overlap no Strava (hence no Garmin-synced) activity."""
    spans = []
    for s in strava_rows:
        begin = _utc(s.get("start_utc"))
        if begin and s.get("elapsed_time_s"):
            spans.append((begin, begin + timedelta(seconds=s["elapsed_time_s"])))
    out = []
    for w in oura.workouts(start, end):
        w_start, w_end = _utc(w.get("start")), _utc(w.get("end"))
        if w_start is None or w_end is None:
            continue
        if not any(w_start < s_end and s_begin < w_end for s_begin, s_end in spans):
            out.append(w)
    return out


# ----- recovery snapshot -------------------------------------------------------------


def recovery_snapshot(date_: str | None = None) -> dict[str, Any]:
    day = localtime.parse_day(date_)
    errors: dict[str, str] = {}
    readiness = _try("garmin_readiness", lambda: garmin_unofficial.training_readiness(date_),
                     errors) or {}
    status = _try("garmin_training_status", lambda: garmin_unofficial.training_load(date_),
                  errors) or {}
    garmin_hrv = _try("garmin_hrv", lambda: garmin.hrv(day.isoformat()), errors) or {}
    oura_day = _try(
        "oura_readiness",
        lambda: (oura_client.by_day("daily_readiness", day, day).get(day.isoformat()) or [{}])[0],
        errors,
    ) or {}
    base = _try("oura_sleep", lambda: oura.baseline(day), errors) or {}

    hrv_b = base.get("hrv_baseline") or {}
    rhr_b = base.get("rhr_baseline") or {}
    overrides, caveats = rules.oura_overrides(
        oura_day.get("temperature_deviation"),
        base.get("hrv_ms"), hrv_b.get("mean"), hrv_b.get("n", 0),
        base.get("rhr"), rhr_b.get("mean"), rhr_b.get("n", 0),
    )
    garmin_score = readiness.get("score")
    if garmin_score is not None and readiness.get("data_date") != day.isoformat():
        caveats.append(
            f"Garmin Training Readiness is from {readiness.get('data_date')}, not "
            f"{day.isoformat()}; it was not used to approve hard training."
        )
        garmin_score = None
    call = rules.training_call(garmin_score, overrides, oura_day.get("score"))
    if base.get("sleep_missing"):
        caveats.append(oura.SLEEP_MISSING.format(day=day.isoformat()))

    def pct(value, mean):
        return round((value - mean) / mean * 100, 1) if value is not None and mean else None

    return {
        "date": day.isoformat(),
        **call,
        "caveats": caveats,
        "garmin": {
            "training_readiness": garmin_score if garmin_score is not None
            else readiness.get("score"),
            "readiness_level": readiness.get("level"),
            "readiness_data_date": readiness.get("data_date"),
            "recovery_hours": readiness.get("recovery_hours"),
            "acute_load": status.get("acute_load"),
            "chronic_load": status.get("chronic_load"),
            "acwr": status.get("acwr"),
            "training_status": status.get("training_status"),
            "hrv_status": garmin_hrv.get("status"),
        },
        "oura": {
            "readiness_score": oura_day.get("score"),
            "temperature_deviation_c": oura_day.get("temperature_deviation"),
            "hrv_ms": base.get("hrv_ms"),
            "hrv_baseline_mean_ms": hrv_b.get("mean"),
            "hrv_vs_baseline_pct": pct(base.get("hrv_ms"), hrv_b.get("mean")),
            "resting_hr": base.get("rhr"),
            "rhr_baseline_mean": rhr_b.get("mean"),
            "rhr_vs_baseline_bpm": round(base["rhr"] - rhr_b["mean"], 1)
            if base.get("rhr") is not None and rhr_b.get("mean") else None,
        },
        "errors": errors,
    }


# ----- weekly review -------------------------------------------------------------------


def _zone_totals(rows: list[dict]) -> dict[str, Any]:
    totals = [0.0] * 5
    measured = 0
    for a in rows:
        zones = a.get("hr_zone_minutes")
        if zones:
            measured += 1
            totals = [t + (z or 0) for t, z in zip(totals, zones, strict=True)]
    total = sum(totals)
    return {
        "zone_minutes": [round(t) for t in totals] if measured else None,
        "easy_pct_z1_z2": round((totals[0] + totals[1]) / total * 100) if total else None,
        "moderate_pct_z3": round(totals[2] / total * 100) if total else None,
        "hard_pct_z4_z5": round((totals[3] + totals[4]) / total * 100) if total else None,
        "activities_with_zones": measured,
        "activities_total": len(rows),
    }


def weekly_review(start: str | None = None, end: str | None = None) -> dict[str, Any]:
    start_d, end_d = localtime.window(start, end, default_days=7, max_days=31)
    length = (end_d - start_d).days + 1
    prev_start, prev_end = start_d - timedelta(days=length), start_d - timedelta(days=1)
    errors: dict[str, str] = {}

    history = _try("strava", lambda: strava.history(str(start_d), str(end_d)), errors) or {}
    rows = history.get("activities", [])
    runs = [a for a in rows if a["sport"] in RUN_SPORTS]
    long_run = max(runs, key=lambda a: a["distance_m"] or 0, default=None)
    per_day: dict[str, float] = {}
    for a in runs:
        if a["distance_m"] is not None:
            day = a["start_local"][:10]
            per_day[day] = per_day.get(day, 0) + a["distance_m"]
    sports: dict[str, dict[str, float]] = {}
    for a in rows:
        entry = sports.setdefault(a["sport"] or "Unknown", {"count": 0, "moving_min": 0})
        entry["count"] += 1
        entry["moving_min"] += round((a["moving_time_s"] or 0) / 60)

    g_rows = (_try("garmin_activities", lambda: garmin.activity_window(start_d, end_d), errors)
              or ([], False))[0]
    status_end = _try("garmin_training_status",
                      lambda: garmin_unofficial.training_load(end_d.isoformat()), errors) or {}
    status_start = _try("garmin_training_status_start",
                        lambda: garmin_unofficial.training_load(prev_end.isoformat()),
                        errors) or {}
    nights = _try("oura_sleep", lambda: oura.nightly_series(start_d, end_d), errors) or []
    prev_nights = _try("oura_sleep_previous",
                       lambda: oura.nightly_series(prev_start, prev_end), errors) or []
    extra = _try("oura_workouts", lambda: unrecorded_workouts(start_d, end_d, rows), errors) or []

    def mean(values):
        return oura.stats(values)["mean"]

    def load_change(key):
        a, b = status_start.get(key), status_end.get(key)
        return round(b - a, 1) if a is not None and b is not None else None

    return {
        "start": str(start_d),
        "end": str(end_d),
        "strava_complete": history.get("complete"),
        "running": {
            "distance_km": round(sum(a["distance_m"] or 0 for a in runs) / 1000, 1),
            "climbing_m": round(sum(a["elevation_gain_m"] or 0 for a in runs)),
            "run_count": len(runs),
            "long_run": {
                "date": long_run["start_local"][:10],
                "name": long_run["name"],
                "distance_km": round(long_run["distance_m"] / 1000, 1),
                "moving_min": round(long_run["moving_time_s"] / 60),
                "sport": long_run["sport"],
            } if long_run and long_run["distance_m"] else None,
            "km_per_day": {d: round(v / 1000, 1) for d, v in sorted(per_day.items())},
        },
        "all_sports": sports,
        "intensity_mix": _zone_totals(g_rows),
        "load": {
            "training_status": status_end.get("training_status"),
            "acute_load": status_end.get("acute_load"),
            "chronic_load": status_end.get("chronic_load"),
            "acwr": status_end.get("acwr"),
            "acute_change_vs_period_start": load_change("acute_load"),
            "chronic_change_vs_period_start": load_change("chronic_load"),
            "load_focus": status_end.get("load_focus"),
        },
        "sleep_hrv": {
            "nights": nights,
            "sleep_min_mean": mean([n["sleep_min"] for n in nights]),
            "hrv_ms_mean": mean([n["hrv_ms"] for n in nights]),
            "rhr_mean": mean([n["rhr"] for n in nights]),
            "previous_period": {
                "sleep_min_mean": mean([n["sleep_min"] for n in prev_nights]),
                "hrv_ms_mean": mean([n["hrv_ms"] for n in prev_nights]),
                "rhr_mean": mean([n["rhr"] for n in prev_nights]),
            },
        },
        "oura_only_workouts": extra,
        "errors": errors,
    }


# ----- VO2 max progress ------------------------------------------------------------------


def _pace_at_hr(streams: dict[str, Any], target_hr: int, band: int) -> tuple[float | None, int]:
    def channel(name):
        return (streams.get(name) or {}).get("data") or []

    hr, vel, moving = channel("heartrate"), channel("velocity_smooth"), channel("moving")
    speeds = [
        v for i, (h, v) in enumerate(zip(hr, vel, strict=False))
        if h is not None and v and v > 0.5 and abs(h - target_hr) <= band
        and (not moving or moving[i])
    ]
    if len(speeds) < 120:
        return None, len(speeds)
    return round(1000 / statistics.median(speeds), 1), len(speeds)


def _streams(activity_id: int) -> dict[str, Any]:
    keys = "distance,heartrate,moving,time,velocity_smooth"
    return cache.get_or_fetch(
        "strava_streams",
        "strava_streams_v1",
        {"id": activity_id, "keys": keys},
        lambda: strava.client._get(
            f"/activities/{activity_id}/streams", {"keys": keys, "key_by_type": True}
        ),
    )


def _slope_per_30d(points: list[tuple[date, float]]) -> float | None:
    if len(points) < 3:
        return None
    xs = [(d - points[0][0]).days for d, _ in points]
    ys = [v for _, v in points]
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    denom = sum((x - mx) ** 2 for x in xs)
    return round(sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / denom * 30, 2) \
        if denom else None


def vo2max_progress(
    start: str | None = None,
    end: str | None = None,
    target_hr: int = 140,
    hr_band: int = 3,
    max_runs: int = 12,
) -> dict[str, Any]:
    start_d, end_d = localtime.window(start, end, default_days=180, max_days=366)
    if not 100 <= target_hr <= 190 or not 1 <= hr_band <= 10 or not 1 <= max_runs <= 30:
        raise ValueError("target_hr 100..190, hr_band 1..10, max_runs 1..30.")
    errors: dict[str, str] = {}

    def vo2_history():
        rows, chunk = [], start_d
        while chunk <= end_d:
            chunk_end = min(end_d, chunk + timedelta(days=89))
            rows.extend(garmin.vo2_max_history(chunk, chunk_end))
            chunk = chunk_end + timedelta(days=1)
        return rows

    vo2 = _try("garmin_vo2_max", vo2_history, errors) or []
    changes = [
        r for i, r in enumerate(vo2) if i == 0 or r["run_vo2_max"] != vo2[i - 1]["run_vo2_max"]
    ]

    g_rows = (_try("garmin_activities", lambda: garmin.activity_window(start_d, end_d), errors)
              or ([], False))[0]
    weekly: dict[str, float] = {}
    for a in g_rows:
        zones = a.get("hr_zone_minutes")
        if zones and a.get("start_local"):
            y, w, _ = date.fromisoformat(a["start_local"][:10]).isocalendar()
            weekly[f"{y}-W{w:02d}"] = weekly.get(f"{y}-W{w:02d}", 0) + (zones[3] or 0) + (
                zones[4] or 0)
    z45 = [{"week": k, "z4_z5_min": round(v)} for k, v in sorted(weekly.items())]

    history = _try("strava", lambda: strava.history(str(start_d), str(end_d)), errors) or {}
    easy = sorted(
        (
            a for a in history.get("activities", [])
            if a["sport"] == "Run" and (a["distance_m"] or 0) >= 5000
            and a["avg_hr_bpm"] is not None
            and target_hr - 15 <= a["avg_hr_bpm"] <= target_hr + 8
            and (a["elevation_gain_m"] or 0) / ((a["distance_m"] or 1) / 1000) < 15
        ),
        key=lambda a: a["start_local"],
    )
    if len(easy) > max_runs:
        step = len(easy) / max_runs
        easy = [easy[int(i * step)] for i in range(max_runs)]
    pace_points = []
    for a in easy:
        streams = _try(f"strava_streams_{a['id']}", lambda a=a: _streams(a["id"]), errors)
        if not isinstance(streams, dict):
            continue
        pace, n = _pace_at_hr(streams, target_hr, hr_band)
        pace_points.append({"date": a["start_local"][:10], "activity_id": a["id"],
                            "pace_s_per_km": pace, "samples_in_band": n})
    measured = [(date.fromisoformat(p["date"]), p["pace_s_per_km"]) for p in pace_points
                if p["pace_s_per_km"] is not None]

    nights = _try("oura_sleep", lambda: oura.nightly_series(start_d, end_d), errors) or []
    rhr_weekly: dict[str, list[float]] = {}
    for n in nights:
        if n["rhr"] is not None:
            y, w, _ = date.fromisoformat(n["date"]).isocalendar()
            rhr_weekly.setdefault(f"{y}-W{w:02d}", []).append(n["rhr"])
    rhr_series = [{"week": k, "rhr_mean": round(statistics.fmean(v), 1)}
                  for k, v in sorted(rhr_weekly.items())]
    oura_vo2 = _try("oura_vo2_max", lambda: oura.vo2_max(str(start_d), str(end_d)), errors) or {}

    return {
        "start": str(start_d),
        "end": str(end_d),
        "garmin_vo2_max": {
            "changes": changes,
            "first": vo2[0]["run_vo2_max"] if vo2 else None,
            "latest": vo2[-1]["run_vo2_max"] if vo2 else None,
            "latest_date": vo2[-1]["date"] if vo2 else None,
        },
        "weekly_z4_z5_minutes": z45,
        "pace_at_fixed_hr": {
            "target_hr": target_hr,
            "band_bpm": hr_band,
            "runs": pace_points,
            "trend_s_per_km_per_30d": _slope_per_30d(measured),
            "method": "Road runs ≥5 km with average HR near the target and <15 m climb per km. "
            "Median moving pace of samples within the HR band (≥120 samples). Negative trend "
            "means faster at the same heart rate. Heat, terrain and fatigue add noise.",
        },
        "oura_resting_hr_weekly": rhr_series,
        "oura_vo2_max_cross_check": (oura_vo2.get("days") or [None])[-1],
        "errors": errors,
    }
