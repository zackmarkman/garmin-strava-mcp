"""Shared retry helper: 429 with Retry-After, backoff, and give-up behaviour."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import httpx
import pytest

from src import http
from src.strava import client as strava
from tests import fakes


def sequence(*responses):
    calls = []

    def handler(request):
        calls.append(request)
        return responses[min(len(calls), len(responses)) - 1]

    return fakes.client(handler), calls


def test_429_honours_retry_after_then_succeeds():
    client, calls = sequence(httpx.Response(429, headers={"Retry-After": "3"}),
                             httpx.Response(200, json={"ok": True}))
    waits = []
    response = http.request("GET", "https://x.test/a", service="Oura", client=client,
                            sleep=waits.append)
    assert response.json() == {"ok": True}
    assert waits == [3.0] and len(calls) == 2


def test_retry_after_http_date_is_parsed():
    when = format_datetime(datetime.now(UTC) + timedelta(seconds=5), usegmt=True)
    client, _ = sequence(httpx.Response(429, headers={"Retry-After": when}),
                         httpx.Response(200))
    waits = []
    http.request("GET", "https://x.test", service="Oura", client=client, sleep=waits.append)
    assert 0 < waits[0] <= 6


def test_long_retry_after_raises_immediately():
    client, calls = sequence(httpx.Response(429, headers={"Retry-After": "900"}))
    with pytest.raises(http.RateLimited, match="Retry after about 900"):
        http.request("GET", "https://x.test", service="Strava", client=client,
                     sleep=fakes.no_sleep)
    assert len(calls) == 1


def test_429_without_hint_backs_off_then_gives_up():
    client, calls = sequence(httpx.Response(429))
    waits = []
    with pytest.raises(http.RateLimited):
        http.request("GET", "https://x.test", service="Garmin Personal", client=client,
                     sleep=waits.append, max_attempts=3, base_delay_s=1)
    assert len(calls) == 3 and len(waits) == 2 and waits[1] > waits[0]


def test_5xx_retried_and_other_4xx_returned():
    client, calls = sequence(httpx.Response(503), httpx.Response(404))
    response = http.request("GET", "https://x.test", service="Oura", client=client,
                            sleep=fakes.no_sleep)
    assert response.status_code == 404 and len(calls) == 2


def test_strava_uses_shared_helper(monkeypatch):
    client, calls = sequence(httpx.Response(429, headers={"Retry-After": "600"}))
    monkeypatch.setattr(strava, "_http", client)
    monkeypatch.setattr(strava, "_access_token", lambda: "t")
    with pytest.raises(http.RateLimited, match="Strava"):
        strava._get("/athlete")
    assert len(calls) == 1
