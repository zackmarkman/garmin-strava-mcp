"""Oura MCP tools. Anything that covers today is never cached: Oura data for the
current day keeps changing, and last night's sleep only arrives after the Oura app
is opened."""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP

from .. import cache, localtime
from . import data


def _cached(name: str, start, end, args: dict[str, Any], fetch, refresh: bool) -> Any:
    store = end < localtime.today()  # never cache a window that reaches today
    return cache.get_or_fetch(
        "oura", name, {"start": str(start), "end": str(end), **args}, fetch,
        refresh=refresh, store=store,
    )


def register(mcp: FastMCP) -> None:
    @mcp.tool
    def oura_daily_summary(date: str | None = None, refresh: bool = False) -> dict[str, Any]:
        """Oura day: readiness score with contributors and temperature deviation (°C),
        sleep score, main sleep (duration, HRV, lowest HR), and activity (steps, calories,
        activity minutes). Default today. Says so when last night's sleep has not synced."""
        day = localtime.parse_day(date)
        return _cached("oura_daily_v1", day, day, {},
                       lambda: data.daily_summary(day.isoformat()), refresh)

    @mcp.tool
    def oura_sleep(date: str | None = None, refresh: bool = False) -> dict[str, Any]:
        """Oura main sleep for the night ending on `date` (wake day): stages, efficiency,
        latency, average HRV, average and lowest heart rate, bedtimes with UTC offset, plus
        naps. Oura owns sleep duration, stages and score."""
        day = localtime.parse_day(date)
        return _cached("oura_sleep_v1", day, day, {},
                       lambda: data.sleep_detail(day.isoformat()), refresh)

    @mcp.tool
    def oura_hrv_rhr_trend(
        start_date: str | None = None, end_date: str | None = None, refresh: bool = False
    ) -> dict[str, Any]:
        """Nightly Oura HRV (ms) and resting heart rate (lowest sleeping HR) per wake day with
        mean/min/max/sd and second-half-minus-first-half change. Default last 28 days, max
        180. Oura owns HRV and RHR trends; compare only with Oura's own history."""
        s, e = localtime.window(start_date, end_date, default_days=28, max_days=180)
        return _cached("oura_trend_v1", s, e, {},
                       lambda: data.hrv_rhr_trend(str(s), str(e)), refresh)

    @mcp.tool
    def oura_heart_rate(
        start_datetime: str,
        end_datetime: str,
        bucket_minutes: int = 60,
        refresh: bool = False,
    ) -> dict[str, Any]:
        """Oura heart rate between two ISO datetimes (local time if no offset; max 7 days),
        bucketed (5–1440 min) with avg/min/max per bucket, overall stats and sample sources.
        Oura owns daytime heart rate."""
        day_s = localtime.parse_day(start_datetime[:10])
        day_e = localtime.parse_day(end_datetime[:10])
        return _cached(
            "oura_hr_v1", day_s, day_e,
            {"s": start_datetime, "e": end_datetime, "b": bucket_minutes},
            lambda: data.heart_rate(start_datetime, end_datetime, bucket_minutes), refresh,
        )

    @mcp.tool
    def oura_resilience(
        start_date: str | None = None, end_date: str | None = None, refresh: bool = False
    ) -> dict[str, Any]:
        """Oura resilience level per day with sleep-recovery, daytime-recovery and stress
        contributors. Default last 30 days."""
        s, e = localtime.window(start_date, end_date, default_days=30)
        return _cached("oura_resilience_v1", s, e, {},
                       lambda: data.resilience(str(s), str(e)), refresh)

    @mcp.tool
    def oura_spo2(
        start_date: str | None = None, end_date: str | None = None, refresh: bool = False
    ) -> dict[str, Any]:
        """Oura nightly average SpO2 (%) and breathing disturbance index per day. Default last
        30 days."""
        s, e = localtime.window(start_date, end_date, default_days=30)
        return _cached("oura_spo2_v1", s, e, {}, lambda: data.spo2(str(s), str(e)), refresh)

    @mcp.tool
    def oura_vo2_max(
        start_date: str | None = None, end_date: str | None = None, refresh: bool = False
    ) -> dict[str, Any]:
        """Oura VO2 max estimates. Cross-check only: Garmin VO2 max is the reference."""
        s, e = localtime.window(start_date, end_date, default_days=180)
        return _cached("oura_vo2_v1", s, e, {}, lambda: data.vo2_max(str(s), str(e)), refresh)

    @mcp.tool
    def oura_cardiovascular_age(
        start_date: str | None = None, end_date: str | None = None, refresh: bool = False
    ) -> dict[str, Any]:
        """Oura cardiovascular (vascular) age and pulse wave velocity. Cross-check only."""
        s, e = localtime.window(start_date, end_date, default_days=90)
        return _cached("oura_cva_v1", s, e, {},
                       lambda: data.cardiovascular_age(str(s), str(e)), refresh)

    @mcp.tool
    def oura_tags(
        start_date: str | None = None, end_date: str | None = None, refresh: bool = False
    ) -> dict[str, Any]:
        """Oura lifestyle tags (e.g. alcohol, late meal, sickness, travel) with times and
        comments. Default last 30 days. Oura owns lifestyle tags."""
        s, e = localtime.window(start_date, end_date, default_days=30)
        return _cached("oura_tags_v1", s, e, {}, lambda: data.tags(str(s), str(e)), refresh)
