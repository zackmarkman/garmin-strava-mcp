"""Store a Garmin Connect Personal API key (encrypted) and check that it works.

1. In Garmin Connect web: Settings → Personal API → create a key. Choose a
   validity (30, 90, 180 or 365 days). The key is shown once; copy it.
2. Run:  uv run python scripts/setup_garmin_personal_api.py --days 365
   (or --expires-on YYYY-MM-DD) and paste the key at the prompt.

The script swaps the key for a bearer token once to prove it works (the bearer is
discarded), then saves {api_key, created_on, expires_on} Fernet-encrypted so
get_server_status can warn before expiry. Push it to Fly with
scripts/token_transfer.py (see DEPLOY.md).
"""

from __future__ import annotations

import argparse
import getpass
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import storage  # noqa: E402
from src.garmin import personal  # noqa: E402

VALID_DAYS = (30, 90, 180, 365)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--days", type=int, choices=VALID_DAYS, help="validity chosen in Garmin")
    group.add_argument("--expires-on", help="expiry date shown in Garmin Connect, YYYY-MM-DD")
    args = parser.parse_args()

    created = date.today()
    expires = (
        date.fromisoformat(args.expires_on) if args.expires_on
        else created + timedelta(days=args.days)
    )
    key = getpass.getpass("Paste Garmin Personal API key (input hidden): ").strip()
    if not key:
        raise SystemExit("No key entered.")
    personal.exchange_key(key)  # raises GarminKeyError with guidance if rejected
    storage.save_tokens(
        personal.KEY_STORE,
        {"api_key": key, "created_on": created.isoformat(), "expires_on": expires.isoformat()},
    )
    print(f"Key works and is saved (expires {expires}). Garmin emails a week before expiry.")
    print("Next: `uv run python scripts/token_transfer.py export garmin_personal` (DEPLOY.md).")


if __name__ == "__main__":
    main()
