"""FastMCP entry point. Serves the MCP endpoint plus /sync and /health."""

from __future__ import annotations

from fastmcp import FastMCP
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from . import cache, combined_tools, config
from .auth import TokenAuthMiddleware
from .garmin import tools as garmin_tools
from .oura import tools as oura_tools
from .strava import tools as strava_tools
from .sync import run_sync

INSTRUCTIONS = """\
Personal training data server with three sources: Garmin (Fenix 7 Pro, worn for every
workout and overnight), Oura (Ring, worn all the time) and Strava (activity history;
Garmin syncs to it). All dates are the user's local calendar day; sleep belongs to the
day they woke up.

Which source owns which metric:
- Sleep duration, stages and score: Oura (oura_sleep, oura_daily_summary).
- Overnight HRV and resting heart rate trends: Oura (oura_hrv_rhr_trend). Garmin HRV
  Status (garmin_hrv) is kept because it feeds Garmin readiness. Never compare raw HRV
  values across devices; compare each with its own baseline.
- Training call: Garmin Training Readiness. Below 50 means easy running only. Oura
  overrides it: raised temperature, HRV well below baseline or raised resting heart
  rate means easy, whatever Garmin says. recovery_snapshot applies this rule.
- Workout recording, training load, load focus, training effect, VO2 max, race
  predictor, recovery time and running dynamics: Garmin.
- History, splits, streams, segments, best efforts and shoe mileage: Strava (the
  official Strava MCP covers gear/shoe mileage and zones if connected).
- Steps, daytime movement, daytime heart rate and lifestyle tags: Oura.
- Oura workouts are ignored so runs are not counted twice; weekly_review lists only
  Oura workouts that have no Garmin or Strava record.
- VO2 max comes from Garmin. Oura VO2 max and cardiovascular age are cross-checks only.

Start with recovery_snapshot for "should I train hard today", weekly_review for a
week, vo2max_progress for fitness trends, and activity_pairs to read Garmin and Strava
fields for the same activity. Missing values are null, never zero. When a result has
stale=true, say which day the data is from. If Oura sleep is missing, tell the user to
open the Oura app so it syncs.
"""


def build_mcp() -> FastMCP:
    mcp = FastMCP(name="Garmin_MCP", instructions=INSTRUCTIONS)

    garmin_tools.register(mcp)
    oura_tools.register(mcp)
    strava_tools.register(mcp)
    combined_tools.register(mcp)

    @mcp.tool
    def sync_latest() -> dict:
        """Clear the activity cache and fetch the most recent workout from Garmin and Strava.

        Use this after you finish a workout and sync your watch.
        Returns the latest activity found in each service plus any errors encountered.
        """
        return run_sync()

    @mcp.tool
    def get_server_status() -> dict:
        """Connection health for every source plus credential expiry warnings. Surface any
        `warning` to the user: the Garmin Personal API key expires on the date chosen when
        it was created, and the unofficial Garmin session hard-expires ~90 days after
        authorization."""
        return server_status()

    @mcp.custom_route("/sync", methods=["POST"])
    async def sync_route(_request: Request):
        return JSONResponse(run_sync())

    @mcp.custom_route("/health", methods=["GET"])
    async def health(_request: Request):
        return JSONResponse({"ok": True})

    return mcp


def _check(fn) -> str:
    try:
        fn()
        return "ok"
    except Exception as exc:  # noqa: BLE001
        return f"error: {exc}"


def _personal_only(fn):
    """Probe the Personal API itself; the status must not report the fallback as ok."""
    from .garmin import personal

    def run():
        with personal.session(allow_fallback=False):
            return fn()

    return run


def server_status() -> dict:
    from datetime import date, timedelta

    from . import localtime, storage
    from .garmin import client as garmin_unofficial
    from .garmin import official, personal
    from .oura import client as oura_client
    from .strava.client import latest_activity as strava_latest

    connections = {
        "garmin_personal_api": _check(_personal_only(official.latest_activity)),
        "garmin_unofficial": _check(lambda: garmin_unofficial._call(lambda g: g.get_full_name())),
        "oura": _check(lambda: oura_client.get("/v2/usercollection/personal_info")),
        "strava": _check(strava_latest),
    }

    # The unofficial session hard-expires ~90 days after authorization regardless
    # of use. Warn from day 75 so re-auth happens before failure.
    unofficial: dict = {}
    authorized_at = (storage.load_tokens("garmin") or {}).get("authorized_at")
    if authorized_at:
        auth_date = date.fromisoformat(authorized_at)
        age_days = (localtime.today() - auth_date).days
        expected_expiry = (auth_date + timedelta(days=90)).isoformat()
        unofficial = {"authorized_at": authorized_at, "age_days": age_days,
                      "expected_expiry": expected_expiry}
        if age_days >= 75:
            unofficial["warning"] = (
                f"Unofficial Garmin session is {age_days} days old and hard-expires around "
                f"{expected_expiry}. Re-run scripts/setup_garmin_auth.py before then. Only "
                "readiness, training status/load, race predictor and recovery time depend "
                "on it."
            )
    return {
        "connections": connections,
        "garmin_personal_api_key": personal.key_status(),
        "garmin_personal_api_fallback": {
            **personal.fallback_status(),
            "note": "When active, Personal API tools are served by the unofficial session "
            "and their results carry garmin_route='unofficial_fallback'.",
        },
        "garmin_session": unofficial,
        "oura_tokens": oura_client.token_status(),
        "local_today": str(localtime.today()),
        "cache": cache.stats(),
    }


def main() -> None:
    import uvicorn

    mcp = build_mcp()
    app = mcp.http_app(
        path="/mcp",
        middleware=[Middleware(TokenAuthMiddleware)],
    )
    uvicorn.run(app, host=config.host(), port=config.port())


if __name__ == "__main__":
    main()
