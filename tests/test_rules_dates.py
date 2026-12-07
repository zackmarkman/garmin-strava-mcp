"""Readiness rule, local-day alignment, explicit stale flag, pairing, caching of today."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from src import cache, combined, localtime, rules
from src.garmin import official
from src.oura import client as oura_client
from src.oura import data as oura

# ----- readiness rule ---------------------------------------------------------------


def call(garmin, temp=None, hrv=None, hrv_mean=None, rhr=None, rhr_mean=None, n=28, oura=None):
    overrides, caveats = rules.oura_overrides(temp, hrv, hrv_mean, n, rhr, rhr_mean, n)
    return rules.training_call(garmin, overrides, oura), caveats


@pytest.mark.parametrize(
    ("garmin", "expected"),
    [(49, "easy"), (50, "modify"), (74, "modify"), (75, "go"), (95, "go"), (None, "modify")],
)
def test_garmin_thresholds(garmin, expected):
    assert call(garmin)[0]["decision"] == expected


@pytest.mark.parametrize(
    "kwargs",
    [
        {"temp": 0.6},  # temperature raised
        {"hrv": 40, "hrv_mean": 60},  # HRV 33% below baseline
        {"rhr": 56, "rhr_mean": 49},  # resting HR 7 bpm above baseline
    ],
)
def test_oura_overrides_high_garmin(kwargs):
    result, _ = call(95, **kwargs)
    assert result["decision"] == "easy"
    assert any("overrides Garmin" in r for r in result["reasons"])


def test_small_oura_changes_do_not_override():
    result, _ = call(80, temp=0.3, hrv=55, hrv_mean=60, rhr=52, rhr_mean=49)
    assert result["decision"] == "go"


def test_low_oura_readiness_softens_go():
    assert call(85, oura=62)[0]["decision"] == "modify"


def test_short_baseline_is_not_applied_and_says_so():
    result, caveats = call(90, hrv=30, hrv_mean=60, n=5)
    assert result["decision"] == "go"
    assert any("only 5 nights" in c for c in caveats)


def test_stale_garmin_readiness_cannot_approve_hard_day(monkeypatch):
    today = localtime.today()
    monkeypatch.setattr(combined.garmin_unofficial, "training_readiness", lambda d: {
        "score": 90, "data_date": (today - timedelta(days=2)).isoformat()})
    monkeypatch.setattr(combined.garmin_unofficial, "training_load", lambda d: {})
    monkeypatch.setattr(combined.garmin, "hrv", lambda d: {})
    monkeypatch.setattr(combined.oura_client, "by_day", lambda *a: {})
    monkeypatch.setattr(combined.oura, "baseline", lambda d: {
        "hrv_ms": 60, "hrv_baseline": {"mean": 60, "n": 28},
        "rhr": 48, "rhr_baseline": {"mean": 48, "n": 28}, "sleep_missing": False})
    result = combined.recovery_snapshot(None)
    assert result["decision"] == "modify"
    assert any("not used to approve" in c for c in result["caveats"])
    assert result["errors"] == {}


# ----- local calendar days -------------------------------------------------------------


def test_today_uses_local_timezone_not_server_utc(monkeypatch):
    # 02:30 UTC on Dec 6 is still the evening of Dec 5 in New York.
    fixed = datetime(2026, 12, 6, 2, 30, tzinfo=UTC)
    monkeypatch.setattr(localtime, "now", lambda: fixed.astimezone(localtime.tz()))
    assert localtime.today() == date(2026, 12, 5)


def test_timestamp_day_rules():
    # An offset timestamp keeps its own wall-clock date (where the user was).
    assert localtime.local_day_of("2026-12-05T23:40:00-08:00") == "2026-12-05"
    # A true UTC timestamp is converted to LOCAL_TIMEZONE.
    assert localtime.local_day_of("2026-12-06T03:00:00Z") == "2026-12-05"
    assert localtime.utc_to_local_day("2026-12-06T03:00:00+00:00") == "2026-12-05"
    # Garmin *_TimestampLocal: read as UTC, never shifted (11:21 PM stays 11:21 PM).
    assert localtime.garmin_local_ms(1776640909000) == "2026-04-19T23:21:49"


def test_oura_sleep_assigned_to_wake_day_and_window_padded(monkeypatch):
    queried = {}

    def collection(path, params):
        queried.update(params)
        return [
            {"day": "2026-12-04", "type": "long_sleep", "total_sleep_duration": 25000},
            {"day": "2026-12-05", "type": "long_sleep", "total_sleep_duration": 26000,
             "average_hrv": 58, "lowest_heart_rate": 47,
             "bedtime_start": "2026-12-04T23:10:00-05:00"},
            {"day": "2026-12-05", "type": "sleep", "total_sleep_duration": 1800},
            {"day": "2026-12-06", "type": "long_sleep", "total_sleep_duration": 27000},
        ]

    monkeypatch.setattr(oura_client, "collection", collection)
    result = oura.sleep_detail("2026-12-05")
    assert queried == {"start_date": "2026-12-04", "end_date": "2026-12-06"}
    assert result["average_hrv_ms"] == 58 and result["lowest_hr"] == 47
    assert result["bedtime_start"].startswith("2026-12-04T23:10")  # went to bed the day before
    assert len(result["naps"]) == 1


def test_missing_oura_sleep_says_open_the_app(monkeypatch):
    monkeypatch.setattr(oura_client, "collection", lambda p, q: [])
    result = oura.sleep_detail(None)
    assert result["available"] is False
    assert "open" in result["note"].lower() and "Oura app" in result["note"]


# ----- explicit stale flag ---------------------------------------------------------------


def test_latest_reports_stale_day_instead_of_silently_substituting():
    today = localtime.today()
    populated = today - timedelta(days=2)

    def fetch(day):
        return {"date": day.isoformat(), "value": 7 if day == populated else None}

    result = official.latest(fetch, lambda d: d["value"] is not None, None)
    assert result["stale"] is True and result["stale_days"] == 2
    assert result["data_date"] == populated.isoformat()
    assert result["requested_date"] == today.isoformat()
    assert "showing" in result["note"]


def test_explicit_date_is_never_replaced_by_another_day():
    result = official.latest(lambda d: {"value": None}, lambda d: d["value"] is not None,
                             "2026-11-30")
    assert result["available"] is False and result["data_date"] is None
    assert result["stale"] is False


# ----- caching of today --------------------------------------------------------------------


def test_store_false_never_reads_or_writes_cache():
    calls = []
    for _ in range(2):
        cache.get_or_fetch("oura", "today", {}, lambda: calls.append(1) or 1, store=False)
    assert len(calls) == 2 and cache.stats() == {}


# ----- Garmin ↔ Strava pairing ---------------------------------------------------------------


def test_pairing_by_external_id_then_time():
    garmin = [
        {"id": 23892272848, "start_utc": "2026-08-07 21:25:10", "duration_s": 3586},
        {"id": 2, "start_utc": "2026-08-08 10:00:00", "duration_s": 1800},
        {"id": 3, "start_utc": "2026-08-09 10:00:00", "duration_s": 1800},
    ]
    strava = [
        {"id": 100, "external_id": "garmin_ping_23892272848", "start_utc": "2026-08-07T21:25:12Z",
         "elapsed_time_s": 3590},
        {"id": 200, "external_id": None, "start_utc": "2026-08-08T10:00:45Z",
         "elapsed_time_s": 1810},
        {"id": 300, "external_id": None, "start_utc": "2026-08-10T10:00:00Z",
         "elapsed_time_s": 1800},
    ]
    result = combined.pair(garmin, strava)
    matched = {(p["garmin"]["id"], p["strava"]["id"], p["matched_by"]) for p in result["pairs"]}
    assert matched == {(23892272848, 100, "garmin_activity_id"),
                       (2, 200, "start_time_and_duration")}
    assert [g["id"] for g in result["garmin_only"]] == [3]
    assert [s["id"] for s in result["strava_only"]] == [300]


def test_oura_workouts_only_when_nothing_else_recorded(monkeypatch):
    monkeypatch.setattr(oura, "workouts", lambda s, e: [
        {"activity": "running", "start": "2026-08-07T17:30:00-04:00",
         "end": "2026-08-07T18:20:00-04:00"},
        {"activity": "tennis", "start": "2026-08-08T09:00:00-04:00",
         "end": "2026-08-08T10:30:00-04:00"},
    ])
    strava = [{"start_utc": "2026-08-07T21:25:10Z", "elapsed_time_s": 3586}]
    left = combined.unrecorded_workouts(date(2026, 8, 7), date(2026, 8, 8), strava)
    assert [w["activity"] for w in left] == ["tennis"]
