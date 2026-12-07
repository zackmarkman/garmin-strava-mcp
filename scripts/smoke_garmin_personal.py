"""Live check of the Garmin Personal API response shapes (run once after setup).

Prints, for each endpoint the server uses, whether it answered and the JSON key
structure (keys only, never values), then the parsed tool output for one day.
Use it to confirm the field names in src/garmin/official.py against your account.

    uv run python scripts/smoke_garmin_personal.py [YYYY-MM-DD]
"""

from __future__ import annotations

import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.garmin import official, personal  # noqa: E402


def shape(value, depth=0):
    if depth > 2:
        return "…"
    if isinstance(value, dict):
        return {k: shape(v, depth + 1) for k, v in list(value.items())[:25]}
    if isinstance(value, list):
        return [shape(value[0], depth + 1)] if value else []
    return type(value).__name__


def main() -> None:
    day = date.fromisoformat(sys.argv[1]) if len(sys.argv) > 1 else date.today() - timedelta(1)
    d = day.isoformat()
    endpoints = {
        "daily summaries": ("/usersummary-service/v2/dailysummaries",
                            {"startDate": d, "endDate": d}),
        "sleep": ("/sleep-service/sleep/dailySleep", {"date": d}),
        "hrv": (f"/hrv-service/hrv/{d}", None),
        "body battery": ("/wellness-service/wellness/bodyBattery/reports/daily",
                         {"startDate": d, "endDate": d}),
        "stress": (f"/usersummary-service/stats/stress/daily/{d}/{d}", None),
        "heart rate": ("/wellness-service/wellness/dailyHeartRate", {"date": d}),
        "vo2 max": (f"/metrics-service/metrics/maxmet/daily/{d}/{d}", None),
        "activities": ("/activitylist-service/activities/search/activities",
                       {"start": 0, "limit": 1}),
    }
    with personal.session() as s:
        for name, (path, params) in endpoints.items():
            try:
                print(f"\n== {name}: {shape(s.get(path, params))}")
            except Exception as exc:  # noqa: BLE001
                print(f"\n== {name}: ERROR {exc}")
        print("\n== parsed sleep:", official.sleep(d))
        print("== parsed hrv:", official.hrv(d))
        print("== parsed daily:", official.daily_summary(d))


if __name__ == "__main__":
    main()
