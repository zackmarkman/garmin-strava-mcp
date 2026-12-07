"""Transport for Garmin's official Connect Personal API.

Verified against Garmin's reference client (github.com/garmin/connect-personal-api-python,
Apache-2.0) and the Personal API FAQ, December 2026:

- You generate a Personal API key on Garmin Connect web (Settings → Personal API)
  and choose a validity of 30, 90, 180 or 365 days. Garmin emails about a week
  before it expires. The key is shown once.
- ``POST {BASE}/personalapitoken-service/personal-api/personal-api-key/token``
  with ``Authorization: ApiKey <key>`` returns a bearer JWT as plain text. The
  token lasts 24 hours (or until the key expires). There is no refresh token.
- Data calls send ``Authorization: Bearer <jwt>``.
- No rate limit is published, so 429s go through the shared retry helper.

We swap the key for a fresh bearer at the start of every tool call and keep the
bearer only in memory for that call. It is never written to disk or logged.

Fallback (December 2026): Garmin's Cloudflare front door answers token requests
from Fly's data-centre network with an empty 500, while the same request from a
home connection succeeds. When the Personal API can't be used, ``session()``
serves the same paths through the unofficial session instead (connectapi.garmin.com
exposes identical paths and response shapes, verified live). Results then carry
``garmin_route: "unofficial_fallback"``. We do not try to get around Cloudflare.
"""

from __future__ import annotations

import contextvars
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from typing import Any

import httpx

from .. import http, localtime, storage

BASE_URL = "https://personal.connectapi.garmin.com"
TOKEN_PATH = "/personalapitoken-service/personal-api/personal-api-key/token"
KEY_STORE = "garmin_personal"
KEY_ENV = "GARMIN_PERSONAL_API_KEY"
KEY_EXPIRES_ENV = "GARMIN_PERSONAL_API_KEY_EXPIRES"
KEY_MSG = (
    "Garmin Personal API key is missing, expired or was rejected. Create a new key in "
    "Garmin Connect web (Settings → Personal API), then run "
    "scripts/setup_garmin_personal_api.py and push it to Fly (see DEPLOY.md)."
)

_active: contextvars.ContextVar[_Session | None] = contextvars.ContextVar(
    "garmin_personal_session", default=None
)
_http = httpx.Client(timeout=30)
# After a failed swap, skip the Personal API for this long. Garmin reportedly caps token
# requests ("limit":100, window unknown), so never hammer the token endpoint.
FALLBACK_HOLD_S = 6 * 3600
_unreachable: dict[str, Any] = {"until": 0.0, "reason": None}


class GarminKeyError(RuntimeError):
    """The Personal API key is missing, expired or rejected."""


def key_record() -> dict[str, Any] | None:
    """The stored key record, or one built from env vars. Never logged."""
    env_key = os.environ.get(KEY_ENV, "").strip()
    if env_key:
        return {
            "api_key": env_key,
            "expires_on": os.environ.get(KEY_EXPIRES_ENV, "").strip() or None,
            "source": "env",
        }
    record = storage.load_tokens(KEY_STORE)
    if record and record.get("api_key"):
        return {**record, "source": "database"}
    return None


def key_status() -> dict[str, Any]:
    """Key expiry info for get_server_status. Contains no secret material."""
    record = key_record()
    if not record:
        return {"configured": False, "warning": KEY_MSG}
    out: dict[str, Any] = {
        "configured": True,
        "source": record["source"],
        "created_on": record.get("created_on"),
        "expires_on": record.get("expires_on"),
    }
    if record.get("expires_on"):
        days_left = (date.fromisoformat(record["expires_on"]) - localtime.today()).days
        out["days_left"] = days_left
        if days_left < 0:
            out["warning"] = f"Garmin Personal API key expired on {record['expires_on']}. {KEY_MSG}"
        elif days_left <= 14:
            out["warning"] = (
                f"Garmin Personal API key expires on {record['expires_on']} "
                f"({days_left} days). Create a new key and run "
                "scripts/setup_garmin_personal_api.py before then."
            )
    else:
        out["warning"] = (
            "Key expiry date unknown. Re-run scripts/setup_garmin_personal_api.py with "
            "--expires-on so the server can warn you before it lapses."
        )
    return out


def exchange_key(
    api_key: str, *, client: httpx.Client | None = None, max_attempts: int = 4
) -> str:
    """Swap a Personal API key for a 24-hour bearer JWT."""
    response = http.request(
        "POST",
        BASE_URL + TOKEN_PATH,
        service="Garmin Personal",
        client=client or _http,
        headers={"Accept": "*/*", "Authorization": f"ApiKey {api_key}"},
        max_attempts=max_attempts,
    )
    if response.status_code in (401, 403):
        raise GarminKeyError(KEY_MSG)
    response.raise_for_status()
    token = response.text.strip()
    if token.count(".") != 2:
        raise GarminKeyError("Garmin token endpoint did not return a bearer token. " + KEY_MSG)
    return token


class _Session:
    route = "personal_api"
    fallback_reason: str | None = None

    def __init__(self, bearer: str, client: httpx.Client):
        self._headers = {"Accept": "application/json", "Authorization": f"Bearer {bearer}"}
        self._client = client

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        response = self._raw(path, params, accept="application/json")
        return response.json() if response.content else None

    def get_bytes(self, path: str) -> bytes:
        accept = "application/zip, application/x-zip-compressed, application/octet-stream"
        return self._raw(path, None, accept=accept).content

    def _raw(self, path: str, params: dict[str, Any] | None, *, accept: str) -> httpx.Response:
        response = http.request(
            "GET",
            BASE_URL + path,
            service="Garmin Personal",
            client=self._client,
            headers={**self._headers, "Accept": accept},
            params=params,
        )
        if response.status_code in (401, 403):
            raise GarminKeyError(KEY_MSG)
        if response.status_code == 404:
            raise ValueError("Garmin returned 404: not found or not available for this account.")
        if response.status_code == 400:
            raise ValueError(f"Garmin rejected the request (400): {response.text[:200]}")
        response.raise_for_status()
        return response


class _FallbackSession:
    """Same interface as _Session, served by the unofficial garminconnect login."""

    route = "unofficial_fallback"

    def __init__(self, reason: str):
        self.fallback_reason = reason

    def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        from . import client as unofficial  # lazy: client imports this module's users

        return unofficial._call(
            lambda g: g.connectapi(path, params=params) if params else g.connectapi(path)
        )

    def get_bytes(self, path: str) -> bytes:
        from . import client as unofficial

        return unofficial._call(lambda g: g.download(path))


def _personal_session(http_client: httpx.Client) -> _Session:
    record = key_record()
    if not record:
        raise GarminKeyError(KEY_MSG)
    if record.get("expires_on") and date.fromisoformat(record["expires_on"]) < localtime.today():
        raise GarminKeyError(
            f"Garmin Personal API key expired on {record['expires_on']}. {KEY_MSG}"
        )
    return _Session(exchange_key(record["api_key"], client=http_client, max_attempts=1),
                    http_client)


def fallback_status() -> dict[str, Any]:
    active = _unreachable["until"] > time.time()
    return {"active": active, "reason": _unreachable["reason"] if active else None}


@contextmanager
def session(
    *, client: httpx.Client | None = None, allow_fallback: bool = True
) -> Iterator[_Session | _FallbackSession]:
    """One bearer per tool call; nested calls in the same call stack reuse it.

    If the Personal API key swap fails for any reason (key missing or expired,
    Cloudflare 5xx, network), fall back to the unofficial session and remember
    the failure for 6 hours so later calls don't spend token requests or wait on retries.
    """
    existing = _active.get()
    if existing is not None:
        yield existing
        return
    current: _Session | _FallbackSession
    if allow_fallback and _unreachable["until"] > time.time():
        current = _FallbackSession(_unreachable["reason"])
    else:
        try:
            current = _personal_session(client or _http)
        except Exception as exc:  # noqa: BLE001
            if not allow_fallback:
                raise
            reason = f"Personal API unavailable ({' '.join(str(exc).split())[:160]})"
            _unreachable.update(until=time.time() + FALLBACK_HOLD_S, reason=reason)
            current = _FallbackSession(reason)
    token = _active.set(current)
    try:
        yield current
    finally:
        _active.reset(token)


def route() -> dict[str, Any]:
    """Which route served the current call, for tagging tool results."""
    current = _active.get()
    if current is None or current.route == "personal_api":
        return {}
    return {"garmin_route": current.route, "fallback_reason": current.fallback_reason}
