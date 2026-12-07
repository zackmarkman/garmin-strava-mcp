"""MCP registrations for the cross-source tools in combined.py."""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP

from . import cache, combined, localtime
from .garmin import personal


def _with_route(fetch):
    """One Garmin session for the whole combined call, tagged with its route."""

    def run():
        # session() never raises when fallback is allowed: it falls back instead.
        with personal.session():
            return {**fetch(), **personal.route()}

    return run


def _cached(name: str, start, end, args: dict[str, Any], fetch, refresh: bool) -> Any:
    return cache.get_or_fetch(
        "combined", name, {"start": str(start), "end": str(end), **args}, _with_route(fetch),
        refresh=refresh, store=end < localtime.today(),
    )


def register(mcp: FastMCP) -> None:
    @mcp.tool
    def recovery_snapshot(date: str | None = None, refresh: bool = False) -> dict[str, Any]:
        """Today's (or `date`'s) training call: go, modify or easy, with reasons. Puts Garmin
        Training Readiness, recovery time and acute/chronic load next to Oura readiness,
        HRV and resting HR versus their own 28-night baselines, and temperature change.
        Rule: Garmin readiness below 50 means easy; raised Oura temperature, HRV well below
        baseline or raised resting HR means easy whatever Garmin says."""
        day = localtime.parse_day(date)
        return _cached("recovery_snapshot_v1", day, day, {},
                       lambda: combined.recovery_snapshot(date), refresh)

    @mcp.tool
    def weekly_review(
        start_date: str | None = None, end_date: str | None = None, refresh: bool = False
    ) -> dict[str, Any]:
        """Training week review (default last 7 days, max 31): running distance, climbing,
        long run, sports mix, easy/hard split from Garmin HR-zone time, load trend and focus,
        Oura sleep/HRV/RHR versus the previous period, and Oura-only workouts."""
        s, e = localtime.window(start_date, end_date, default_days=7, max_days=31)
        return _cached("weekly_review_v1", s, e, {},
                       lambda: combined.weekly_review(str(s), str(e)), refresh)

    @mcp.tool
    def vo2max_progress(
        start_date: str | None = None,
        end_date: str | None = None,
        target_hr: int = 140,
        hr_band: int = 3,
        max_runs: int = 12,
        refresh: bool = False,
    ) -> dict[str, Any]:
        """VO2 max progress (default last 180 days, max 366): Garmin VO2 max history, weekly
        zone 4–5 minutes, pace at a fixed heart rate on easy road runs (Strava streams,
        up to `max_runs` runs), Oura resting HR trend and Oura VO2 max as a cross-check."""
        s, e = localtime.window(start_date, end_date, default_days=180, max_days=366)
        return _cached(
            "vo2max_progress_v1", s, e, {"hr": target_hr, "band": hr_band, "runs": max_runs},
            lambda: combined.vo2max_progress(str(s), str(e), target_hr, hr_band, max_runs),
            refresh,
        )

    @mcp.tool
    def activity_pairs(
        start_date: str | None = None, end_date: str | None = None, refresh: bool = False
    ) -> dict[str, Any]:
        """Pair each Garmin activity with its Strava copy (by Garmin activity ID in Strava's
        external_id, else start time within 2 min and similar duration) so both sets of
        fields can be read together. Default last 7 days, max 92."""
        s, e = localtime.window(start_date, end_date, default_days=7, max_days=92)
        return _cached("activity_pairs_v1", s, e, {},
                       lambda: combined.activity_pairs(str(s), str(e)), refresh)
