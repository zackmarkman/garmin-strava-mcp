"""Garmin MCP tools. Two routes behind one set of garmin_* names:

- official Personal API (``official.py``): daily summary, sleep, HRV, Body Battery,
  stress, heart rate, VO2 max, activities, activity details, FIT download.
- unofficial login (``client.py``): Training Readiness, Training Status, acute and
  chronic load, load focus, race predictor, recovery time.
"""

from __future__ import annotations

from typing import Any

from fastmcp import FastMCP

from .. import cache, localtime
from . import client, official, personal


def _via_personal(fn):
    """Run a Personal-API fetch in one session and tag which route served it.

    If the Personal API is unavailable the session falls back to the unofficial
    login; if that fails too, say both failed.
    """

    def run():
        with personal.session():
            try:
                result = fn()
            except Exception as exc:
                tag = personal.route()
                if tag:
                    raise RuntimeError(
                        f"{tag['fallback_reason']}; the unofficial fallback also failed: {exc}"
                    ) from exc
                raise
            tag = personal.route()
            return {**result, **tag} if isinstance(result, dict) and tag else result

    return run


def _key_date(date_: str | None) -> str:
    """Cache key date. "Latest" lookups are keyed on today's local date, so a cached
    answer never survives past midnight (an October audit cache-retention bug)."""
    return localtime.parse_day(date_).isoformat() if date_ else f"latest@{localtime.today()}"


def register(mcp: FastMCP) -> None:
    @mcp.tool
    def garmin_daily_summary(date: str | None = None, refresh: bool = False) -> dict[str, Any]:
        """Garmin daily totals: steps, distance, calories, intensity minutes, floors, resting HR.

        `date` YYYY-MM-DD (local day). If omitted, uses today or the latest synced day and
        says so via `data_date` and `stale`. Steps and daytime movement are Oura-owned;
        use oura_daily_summary first.
        """
        return cache.get_or_fetch(
            "wellness", "garmin_daily_v2", {"date": _key_date(date)},
            _via_personal(lambda: official.daily_summary(date)), refresh=refresh,
        )

    @mcp.tool
    def garmin_sleep(date: str | None = None, refresh: bool = False) -> dict[str, Any]:
        """Garmin sleep for the night ending on `date` (wake day). Sleep is Oura-owned;
        use this only for Garmin-specific checks. `start_local`/`end_local` are local
        wall-clock times: display as-is, do not convert time zones. `stale` and
        `data_date` show which night the data is from.
        """
        return cache.get_or_fetch(
            "sleep", "garmin_sleep_v2", {"date": _key_date(date)},
            _via_personal(lambda: official.sleep(date)), refresh=refresh,
        )

    @mcp.tool
    def garmin_body_battery(days: int = 1, refresh: bool = False) -> dict[str, Any]:
        """Body Battery charged, drained, high and low per local day for the last `days`
        (1–28). Missing days are listed, never shown as zero."""
        return cache.get_or_fetch(
            "wellness", "garmin_body_battery_v2", {"days": days, "today": str(localtime.today())},
            _via_personal(lambda: official.body_battery(days)), refresh=refresh,
        )

    @mcp.tool
    def garmin_hrv(date: str | None = None, refresh: bool = False) -> dict[str, Any]:
        """Garmin HRV Status (feeds Garmin Training Readiness): status, last-night and weekly
        averages, baseline band, all in ms. Compare only with Garmin's own baseline, never
        with Oura HRV. If `date` is omitted, `data_date`/`stale` show which night is used.
        """
        return cache.get_or_fetch(
            "wellness", "garmin_hrv_v2", {"date": _key_date(date)},
            _via_personal(lambda: official.hrv(date)), refresh=refresh,
        )

    @mcp.tool
    def garmin_stress(
        start_date: str | None = None, end_date: str | None = None, refresh: bool = False
    ) -> dict[str, Any]:
        """Garmin all-day stress per local day (avg, max, rest and high-stress minutes) for
        an inclusive range (default today, max 92 days; fetched 7 days at a time)."""
        return cache.get_or_fetch(
            "wellness", "garmin_stress_v2",
            {"start": start_date, "end": end_date, "today": str(localtime.today())},
            _via_personal(lambda: official.stress(start_date, end_date)), refresh=refresh,
        )

    @mcp.tool
    def garmin_heart_rate(date: str | None = None, refresh: bool = False) -> dict[str, Any]:
        """Garmin heart rate for one local day: resting, min, max, 7-day resting average and
        hourly averages. Daytime HR trends are Oura-owned; prefer oura_heart_rate."""
        return cache.get_or_fetch(
            "wellness", "garmin_heart_rate", {"date": localtime.parse_day(date).isoformat()},
            _via_personal(lambda: official.heart_rate(date)), refresh=refresh,
        )

    @mcp.tool
    def garmin_vo2_max(date: str | None = None, refresh: bool = False) -> dict[str, Any]:
        """Garmin VO2 max (run and bike) and fitness age: the reference VO2 max. If `date`
        is omitted, returns the latest estimate in the last 30 days with its `data_date`.
        For history use vo2max_progress."""
        return cache.get_or_fetch(
            "training", "garmin_vo2_v2", {"date": _key_date(date)},
            _via_personal(lambda: official.vo2_max(date)), refresh=refresh,
        )

    @mcp.tool
    def garmin_recent_activities(
        start_date: str | None = None,
        end_date: str | None = None,
        offset: int = 0,
        limit: int = 20,
        refresh: bool = False,
    ) -> dict[str, Any]:
        """Garmin activities in an inclusive local-date range (default last 30 days): distance,
        duration, pace, HR, time in HR zones, training effect, training load and running
        dynamics. Paged: follow `next_offset`. Check `complete`."""
        return cache.get_or_fetch(
            "activity_list", "garmin_recent_v2",
            {"start": start_date, "end": end_date, "offset": offset, "limit": limit,
             "today": str(localtime.today())},
            _via_personal(lambda: official.activities(start_date, end_date, offset, limit)),
            refresh=refresh,
        )

    @mcp.tool
    def garmin_activity_details(activity_id: int, refresh: bool = False) -> dict[str, Any]:
        """One Garmin activity: distance, pace, HR zones, training effect, load and running
        dynamics. Splits and laps are Strava-owned (strava_activity_details on the paired
        activity; see activity_pairs)."""
        return cache.get_or_fetch(
            "activity_detail", "garmin_detail_v2", {"id": activity_id},
            _via_personal(lambda: official.activity_details(activity_id)), refresh=refresh,
        )

    @mcp.tool
    def garmin_activity_fit(
        activity_id: int, include_data: bool = False, refresh: bool = False
    ) -> dict[str, Any]:
        """Original FIT file for a Garmin activity (zipped). Returns size and checksum; with
        include_data=true also base64 data when under 512 KB."""
        return cache.get_or_fetch(
            "activity_detail", "garmin_fit", {"id": activity_id, "data": include_data},
            _via_personal(lambda: official.activity_fit(activity_id, include_data)),
            refresh=refresh,
        )

    @mcp.tool
    def garmin_training_readiness(
        date: str | None = None, refresh: bool = False
    ) -> dict[str, Any]:
        """Garmin Training Readiness (0–100), level, factors and recovery hours. This makes the
        training call: below 50 means easy running only. Use recovery_snapshot to apply the
        full rule with Oura. `stale`/`data_date` show which day the score is from."""
        return cache.get_or_fetch(
            "training", "garmin_readiness_v2", {"date": _key_date(date)},
            lambda: client.training_readiness(date), refresh=refresh,
        )

    @mcp.tool
    def garmin_training_load(date: str | None = None, refresh: bool = False) -> dict[str, Any]:
        """Garmin Training Status, acute and chronic load, acute:chronic ratio, and 4-week load
        focus (aerobic low, aerobic high, anaerobic versus targets)."""
        return cache.get_or_fetch(
            "training", "garmin_training_load_v2", {"date": _key_date(date)},
            lambda: client.training_load(date), refresh=refresh,
        )

    @mcp.tool
    def garmin_recovery_time(date: str | None = None, refresh: bool = False) -> dict[str, Any]:
        """Hours until recovered, from Garmin Training Readiness (authoritative), plus the
        latest activity for context."""
        return cache.get_or_fetch(
            "training", "garmin_recovery_v2", {"date": _key_date(date)},
            lambda: client.recovery_time(date), refresh=refresh,
        )

    @mcp.tool
    def garmin_race_predictor(refresh: bool = False) -> dict[str, Any]:
        """Garmin race time predictions (5K, 10K, half, marathon) in seconds. Road races only;
        not a trail or ultra predictor."""
        return cache.get_or_fetch(
            "training", "garmin_race_predictor", {"today": str(localtime.today())},
            client.race_predictor, refresh=refresh,
        )

    @mcp.tool
    def garmin_data_freshness(refresh: bool = False) -> dict[str, Any]:
        """Most recent local day with data for Garmin sleep, HRV, daily summary, Training
        Readiness and activities. Call before reading nulls as 'nothing happened'."""
        return cache.get_or_fetch(
            "wellness", "garmin_freshness_v2", {"today": str(localtime.today())},
            _freshness, refresh=refresh,
        )


def _freshness() -> dict[str, Any]:
    out: dict[str, Any] = {}
    errors: dict[str, str] = {}
    for name, fn in (
        ("sleep", official.sleep),
        ("hrv", official.hrv),
        ("daily_summary", official.daily_summary),
        ("training_readiness", client.training_readiness),
    ):
        try:
            out[name] = fn(None)["data_date"]
        except Exception as exc:  # noqa: BLE001
            out[name], errors[name] = None, str(exc)
    try:
        act = official.latest_activity()
        out["activity"] = (act or {}).get("start_local", "")[:10] or None
    except Exception as exc:  # noqa: BLE001
        out["activity"], errors["activity"] = None, str(exc)
    return {"as_of": str(localtime.today()), "last_populated": out, "errors": errors}
