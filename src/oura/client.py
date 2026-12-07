"""Oura API v2 client (OAuth authorization-code flow).

Verified against Oura's authentication docs and OpenAPI 1.43, December 2026:
- Authorize ``https://cloud.ouraring.com/oauth/authorize``; token
  ``https://api.ouraring.com/oauth/token``. Personal access tokens are deprecated.
- Refresh tokens are single-use: each refresh returns a new pair and invalidates
  the old refresh token.
- Every request needs a non-empty User-Agent.
- 403 means missing scope or an expired Oura membership. 429 carries Retry-After.
- Collection endpoints page with ``next_token``.

Refresh protocol (see ``access_token``): an in-process lock plus a SQLite
``BEGIN IMMEDIATE`` transaction wrap the whole refresh. Inside it we re-read the
stored pair (another refresher may already have rotated it), call Oura, and save
the new pair in the same transaction. The new access token is returned only
after that commit. Any failure rolls back, so the stored pair is never half
written.
"""

from __future__ import annotations

import threading
import time
from datetime import date, timedelta
from typing import Any

import httpx

from .. import config, http, storage

API = "https://api.ouraring.com"
AUTHORIZE_URL = "https://cloud.ouraring.com/oauth/authorize"
TOKEN_URL = "https://api.ouraring.com/oauth/token"
TOKENS_KEY = "oura"
# All data scopes except email. Oura's scope list: email personal daily heartrate
# workout tag session spo2.
SCOPES = "personal daily heartrate workout tag session spo2"
REFRESH_MARGIN_S = 300
MAX_PAGES = 20

AUTH_MSG = "Oura not connected or token revoked — run scripts/setup_oura_auth.py."
MEMBERSHIP_MSG = (
    "Oura returned 403: the Oura membership is inactive or a scope is missing. "
    "The Oura API requires an active membership; re-run scripts/setup_oura_auth.py "
    "if scopes changed."
)

_refresh_lock = threading.Lock()
_http = httpx.Client(timeout=30)


class OuraAuthError(RuntimeError):
    """Tokens missing, refresh token already used, or access revoked."""


def _token_request(data: dict[str, str]) -> dict[str, Any]:
    client_id, client_secret = config.oura_client()
    response = http.request(
        "POST",
        TOKEN_URL,
        service="Oura",
        client=_http,
        data={**data, "client_id": client_id, "client_secret": client_secret},
    )
    if response.status_code in (400, 401):
        raise OuraAuthError(
            "Oura rejected the token request (refresh token already used, expired or "
            f"revoked). {AUTH_MSG}"
        )
    response.raise_for_status()
    payload = response.json()
    return {
        "access_token": payload["access_token"],
        "refresh_token": payload["refresh_token"],
        "expires_at": int(time.time()) + int(payload.get("expires_in") or 86400),
        "refreshed_at": int(time.time()),
    }


def exchange_code(code: str, redirect_uri: str) -> dict[str, Any]:
    return _token_request(
        {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri}
    )


def access_token(force: bool = False) -> str:
    tokens = storage.load_tokens(TOKENS_KEY)
    if not tokens or not tokens.get("refresh_token"):
        raise OuraAuthError(AUTH_MSG)
    if not force and tokens.get("expires_at", 0) - time.time() > REFRESH_MARGIN_S:
        return tokens["access_token"]
    stale_access = tokens.get("access_token")
    with _refresh_lock, storage.token_transaction(TOKENS_KEY) as txn:
        current = txn.load()
        if not current or not current.get("refresh_token"):
            raise OuraAuthError(AUTH_MSG)
        rotated_by_someone_else = current.get("access_token") != stale_access
        fresh_enough = current.get("expires_at", 0) - time.time() > REFRESH_MARGIN_S
        if fresh_enough and (not force or rotated_by_someone_else):
            return current["access_token"]
        new = _token_request(
            {"grant_type": "refresh_token", "refresh_token": current["refresh_token"]}
        )
        txn.save({**current, **new})
    # Commit happened when the `with` block closed; only now hand out the token.
    return new["access_token"]


def get(path: str, params: dict[str, Any] | None = None) -> Any:
    for attempt in (1, 2):
        response = http.request(
            "GET",
            API + path,
            service="Oura",
            client=_http,
            params={k: v for k, v in (params or {}).items() if v is not None},
            headers={"Authorization": f"Bearer {access_token(force=attempt == 2)}"},
        )
        if response.status_code == 401 and attempt == 1:
            continue  # token revoked early: force one refresh, then retry
        if response.status_code == 401:
            raise OuraAuthError(AUTH_MSG)
        if response.status_code == 403:
            raise OuraAuthError(MEMBERSHIP_MSG)
        if response.status_code in (400, 422):
            raise ValueError(f"Oura rejected the request: {response.text[:200]}")
        response.raise_for_status()
        return response.json()
    raise AssertionError("unreachable")


def collection(path: str, params: dict[str, Any]) -> list[dict[str, Any]]:
    """All documents of a collection endpoint, following next_token."""
    docs: list[dict[str, Any]] = []
    token = None
    for _ in range(MAX_PAGES):
        payload = get(path, {**params, "next_token": token})
        docs.extend(payload.get("data") or [])
        token = payload.get("next_token")
        if not token:
            return docs
    raise RuntimeError("Oura pagination exceeded 20 pages; request a shorter range.")


def by_day(endpoint: str, start: date, end: date) -> dict[str, list[dict[str, Any]]]:
    """Documents grouped by their ``day`` field, for an inclusive local-day window.

    Oura's docs don't state whether ``end_date`` is inclusive, so we query one
    day either side and keep only documents whose own ``day`` is in range.
    For sleep, ``day`` is the day you woke up.
    """
    docs = collection(
        f"/v2/usercollection/{endpoint}",
        {
            "start_date": (start - timedelta(days=1)).isoformat(),
            "end_date": (end + timedelta(days=1)).isoformat(),
        },
    )
    grouped: dict[str, list[dict[str, Any]]] = {}
    for doc in docs:
        day = doc.get("day") or doc.get("start_day")
        if day and start.isoformat() <= day <= end.isoformat():
            grouped.setdefault(day, []).append(doc)
    return grouped


def token_status() -> dict[str, Any]:
    tokens = storage.load_tokens(TOKENS_KEY)
    if not tokens:
        return {"connected": False, "warning": AUTH_MSG}
    return {
        "connected": True,
        "access_expires_in_h": round((tokens.get("expires_at", 0) - time.time()) / 3600, 1),
        "last_refresh_epoch": tokens.get("refreshed_at"),
    }
