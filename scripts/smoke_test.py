"""Live end-to-end smoke test against your real accounts (not run in CI).

Calls one representative function per source plus the combined snapshot and prints
a compact result or the error. Uses local credentials in data/mcp.db.

    uv run python scripts/smoke_test.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import combined  # noqa: E402
from src.garmin import client as garmin_unofficial  # noqa: E402
from src.garmin import official  # noqa: E402
from src.oura import data as oura  # noqa: E402
from src.strava import client as strava  # noqa: E402

CHECKS = {
    "garmin personal: sleep": lambda: official.sleep(None),
    "garmin personal: latest activity": official.latest_activity,
    "garmin unofficial: readiness": lambda: garmin_unofficial.training_readiness(None),
    "oura: daily summary": lambda: oura.daily_summary(None),
    "strava: latest activity": strava.latest_activity,
    "combined: recovery snapshot": lambda: combined.recovery_snapshot(None),
}


def main() -> None:
    failures = 0
    for name, fn in CHECKS.items():
        try:
            print(f"OK   {name}: {json.dumps(fn(), default=str)[:300]}")
        except Exception as exc:  # noqa: BLE001
            failures += 1
            print(f"FAIL {name}: {exc}")
    raise SystemExit(1 if failures else 0)


if __name__ == "__main__":
    main()
