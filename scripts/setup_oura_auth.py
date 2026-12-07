"""One-time Oura OAuth bootstrap (authorization-code flow).

Opens Oura's authorization page, listens on localhost for the redirect, exchanges
the code for an access/refresh token pair and stores it Fernet-encrypted in the
local SQLite database. Then push it to Fly with scripts/token_transfer.py (see
DEPLOY.md) — never re-upload the whole database once Oura is connected.

Before running: register an app at https://cloud.ouraring.com/oauth/applications
with an accurate name and description of how the data is used, and add the
redirect URI printed below. Put OURA_CLIENT_ID / OURA_CLIENT_SECRET in .env.
The Oura API requires an active Oura membership (403 otherwise).
"""

from __future__ import annotations

import http.server
import secrets
import socketserver
import sys
import threading
import urllib.parse
import webbrowser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src import config, storage  # noqa: E402
from src.oura import client  # noqa: E402

REDIRECT_PORT = 8722
REDIRECT_URI = f"http://localhost:{REDIRECT_PORT}/callback"


class _Handler(http.server.BaseHTTPRequestHandler):
    code: str | None = None
    error: str | None = None
    state: str = ""

    def do_GET(self):  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path != "/callback":
            self.send_error(404)
            return
        params = urllib.parse.parse_qs(parsed.query)
        if params.get("state", [""])[0] != _Handler.state:
            _Handler.error = "state mismatch (possible stale or forged redirect)"
            self._reply("State mismatch — close this tab and run the script again.")
            return
        if "error" in params:
            _Handler.error = params["error"][0]
            self._reply("Authorization denied — close this window and try again.")
            return
        _Handler.code = params.get("code", [None])[0]
        self._reply("Oura connected. You can close this tab.")

    def _reply(self, text: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        self.wfile.write(f"<h3>{text}</h3>".encode())

    def log_message(self, *_args, **_kwargs):
        return


def main() -> None:
    client_id, _ = config.oura_client()
    _Handler.state = secrets.token_urlsafe(24)
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": REDIRECT_URI,
        "scope": client.SCOPES,
        "state": _Handler.state,
    }
    auth_url = client.AUTHORIZE_URL + "?" + urllib.parse.urlencode(params)
    print(f"Redirect URI to register on your Oura app: {REDIRECT_URI}")
    print("Opening browser for Oura authorization ...")
    threading.Thread(target=webbrowser.open, args=(auth_url,), daemon=True).start()
    print(f"If the browser didn't open, visit:\n  {auth_url}\n")

    with socketserver.TCPServer(("127.0.0.1", REDIRECT_PORT), _Handler) as server:
        server.timeout = 1
        while _Handler.code is None and _Handler.error is None:
            server.handle_request()
    if _Handler.error:
        raise SystemExit(f"Authorization error: {_Handler.error}")

    tokens = client.exchange_code(_Handler.code, REDIRECT_URI)
    storage.save_tokens(client.TOKENS_KEY, {**tokens, "scope": client.SCOPES})
    print("Saved Oura tokens. Checking API access ...")
    try:
        client.get("/v2/usercollection/personal_info")
        print("Oura API reachable.")
    except client.OuraAuthError as exc:
        print(f"Warning: {exc}")
    print("Next: push to Fly with `scripts/token_transfer.py export oura` (see DEPLOY.md).")


if __name__ == "__main__":
    main()
