"""Move ONE credential between databases without overwriting the others.

Why: the server rotates Oura's single-use refresh token on its own. Re-uploading a
whole local mcp.db would replace the server's live Oura token with a dead one, so
credentials are transferred one key at a time.

    # on your laptop, after a setup script:
    uv run python scripts/token_transfer.py export garmin_personal
    # prints an opaque blob (Fernet ciphertext; same FERNET_KEY on both sides)

    # on Fly:
    fly ssh console -C "python scripts/token_transfer.py import garmin_personal <blob>"

Keys: garmin (unofficial session), garmin_personal, oura, strava.
The blob is still encrypted, but treat it like a password anyway.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import storage  # noqa: E402

KEYS = {"garmin", "garmin_personal", "oura", "strava"}


def main() -> None:
    if len(sys.argv) < 3 or sys.argv[1] not in {"export", "import"} or sys.argv[2] not in KEYS:
        raise SystemExit(__doc__)
    action, key = sys.argv[1], sys.argv[2]
    fernet = storage._fernet()
    if action == "export":
        data = storage.load_tokens(key)
        if data is None:
            raise SystemExit(f"No {key} credential in the local database.")
        print(fernet.encrypt(storage.json.dumps(data).encode()).decode())
        return
    if len(sys.argv) != 4:
        raise SystemExit("import needs the blob as the last argument.")
    data = storage.json.loads(fernet.decrypt(sys.argv[3].encode()).decode())
    with storage.token_transaction(key) as txn:
        txn.save(data)
    if key == "garmin":
        print("Imported garmin. Run `fly machine restart` so the server reloads the session.")
    else:
        print(f"Imported {key}. It is read on the next request; no restart needed.")


if __name__ == "__main__":
    main()
