"""Garmin Personal API key swap, expiry warnings, route isolation and audit fixes."""

from __future__ import annotations

from datetime import date, timedelta

import httpx
import pytest

from src import localtime, storage
from src.garmin import client as unofficial
from src.garmin import official, personal
from tests import fakes

TOKEN_URL = personal.BASE_URL + personal.TOKEN_PATH


def save_key(expires_on: date | None = None) -> None:
    record = {"api_key": "k-123", "created_on": "2026-12-01"}
    if expires_on:
        record["expires_on"] = expires_on.isoformat()
    storage.save_tokens(personal.KEY_STORE, record)


class FakeGarmin:
    def __init__(self, routes: dict[str, object] | None = None):
        self.routes = routes or {}
        self.token_calls = 0
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if str(request.url) == TOKEN_URL:
            assert request.method == "POST"
            if request.headers["Authorization"] != "ApiKey k-123":
                return httpx.Response(401)
            self.token_calls += 1
            return httpx.Response(200, text=fakes.fake_jwt())
        assert request.headers["Authorization"].startswith("Bearer ")
        for prefix, payload in self.routes.items():
            if request.url.path.startswith(prefix):
                body = payload(request) if callable(payload) else payload
                return body if isinstance(body, httpx.Response) else httpx.Response(200, json=body)
        return httpx.Response(404)


@pytest.fixture
def garmin(monkeypatch):
    fake = FakeGarmin()
    monkeypatch.setattr(personal, "_http", fakes.client(fake))
    return fake


def test_key_swap_uses_apikey_header_and_never_stores_bearer(garmin):
    save_key(date.today() + timedelta(days=100))
    garmin.routes["/hrv-service/hrv/"] = {"hrvSummary": {"status": "BALANCED",
                                                         "lastNightAvg": 61}}
    result = official.hrv("2026-12-01")
    assert result["status"] == "BALANCED" and result["last_night_avg_ms"] == 61
    assert garmin.token_calls == 1
    stored = storage.load_tokens(personal.KEY_STORE)
    assert set(stored) == {"api_key", "created_on", "expires_on"}  # no bearer persisted


def test_one_swap_per_tool_call_and_fresh_swap_next_call(garmin):
    save_key()
    garmin.routes["/hrv-service/hrv/"] = {"hrvSummary": {}}
    official.hrv(None)  # walks back 7 days, still one key swap
    assert garmin.token_calls == 1
    garmin.token_calls = 0
    with personal.session():
        official.hrv("2026-12-01")
        official.hrv("2026-12-02")
    assert garmin.token_calls == 1


def test_expired_key_fails_before_any_http(garmin):
    save_key(localtime.today() - timedelta(days=1))
    with pytest.raises(personal.GarminKeyError, match="expired"):
        with personal.session(allow_fallback=False):
            official.sleep("2026-12-01")
    assert garmin.requests == []


def test_rejected_key_gives_actionable_message(monkeypatch):
    storage.save_tokens(personal.KEY_STORE, {"api_key": "wrong"})
    monkeypatch.setattr(personal, "_http", fakes.client(FakeGarmin()))
    with pytest.raises(personal.GarminKeyError, match="setup_garmin_personal_api"):
        with personal.session(allow_fallback=False):
            official.sleep("2026-12-01")


@pytest.mark.parametrize(
    ("days_left", "expect_warning"), [(200, False), (10, True), (-3, True)]
)
def test_key_expiry_warnings(days_left, expect_warning):
    save_key(localtime.today() + timedelta(days=days_left))
    status = personal.key_status()
    assert status["days_left"] == days_left
    assert ("warning" in status) is expect_warning


def test_unknown_expiry_and_missing_key_warn():
    assert "warning" in personal.key_status()
    save_key()
    assert "expiry date unknown" in personal.key_status()["warning"]


def test_unofficial_login_failure_only_breaks_its_own_tools(garmin, monkeypatch):
    """Unofficial session gone: readiness reports the session-expired message, while
    Personal API tools keep working."""
    save_key()
    monkeypatch.setattr(unofficial, "_client", None)
    storage.save_tokens(unofficial.TOKENS_KEY, {"session": "corrupted-or-expired"})
    garmin.routes["/sleep-service/sleep/dailySleep"] = {
        "dailySleepDTO": {"sleepTimeSeconds": 27000}
    }
    with pytest.raises(unofficial.GarminAuthError, match="Garmin session expired"):
        unofficial.training_readiness("2026-12-01")
    assert official.sleep("2026-12-01")["duration_s"] == 27000


def test_stress_is_requested_seven_days_at_a_time(garmin):
    save_key()
    windows = []

    def stress(request):
        windows.append(request.url.path.rsplit("/", 2)[-2:])
        return []

    garmin.routes["/usersummary-service/stats/stress/daily/"] = stress
    result = official.stress("2026-11-01", "2026-11-30")
    spans = [(date.fromisoformat(b) - date.fromisoformat(a)).days + 1 for a, b in windows]
    assert max(spans) <= 7 and sum(spans) == 30
    assert all(d["avg_stress"] is None for d in result["days"])  # missing, not zero


def test_activity_details_reads_summary_dto_distance(garmin):
    """October audit: details returned zero distance because the summary sits in
    summaryDTO. Missing values must stay null."""
    save_key()
    garmin.routes["/activity-service/activity/42"] = {
        "activityId": 42,
        "activityName": "Hudson River",
        "activityTypeDTO": {"typeKey": "running"},
        "summaryDTO": {"distance": 10030.0, "duration": 3586.0, "movingDuration": 3500.0,
                       "averageHR": 137.0, "strideLength": 112.0},
    }
    result = official.activity_details(42)
    assert result["distance_m"] == 10030.0
    assert result["pace_s_per_km"] == pytest.approx(349.0, abs=0.1)
    assert result["running_dynamics"]["stride_m"] == 1.12
    assert result["elevation_gain_m"] is None and result["hr_zone_minutes"] is None


def test_activity_list_pages_until_short_page(garmin):
    save_key()
    pages = []

    def search(request):
        start = int(request.url.params["start"])
        pages.append(start)
        count = 100 if start < 200 else 7
        return [{"activityId": start + i, "distance": None} for i in range(count)]

    garmin.routes["/activitylist-service/activities/search/activities"] = search
    result = official.activities("2026-01-01", "2026-12-01", offset=200, limit=20)
    assert pages == [0, 100, 200]
    assert result["complete"] and result["matching_count"] == 207
    assert result["next_offset"] is None and len(result["activities"]) == 7
    assert result["activities"][0]["distance_m"] is None


def test_daily_summary_reads_nested_groups(garmin):
    """Shape recorded from the live Personal API (values replaced)."""
    save_key()
    garmin.routes["/usersummary-service/v2/dailysummaries"] = {"data": [{
        "calendarDate": "2026-12-05",
        "movement": {"steps": {"goal": 8000, "value": 12345, "distanceInMeters": 9876.5},
                     "floorsAscended": {"goal": 10, "value": 7}},
        "calories": {"burnedResting": 1700, "burnedActive": 900, "burnedTotal": 2600},
        "heartRate": {"minValue": 44, "maxValue": 171, "restingValue": 47},
        "intensityMinutes": {"goal": 150, "moderate": 20, "vigorous": 41},
        "stress": {"avgLevel": 28, "maxLevel": 90},
        "bodyBattery": {"minValue": 18, "maxValue": 88},
        "hydration": {},
    }]}
    result = official.daily_summary("2026-12-05")
    assert result["steps"] == 12345 and result["distance_m"] == 9876.5
    assert result["calories_total"] == 2600 and result["resting_hr"] == 47
    assert result["intensity_minutes_vigorous"] == 41 and result["body_battery_low"] == 18
    assert result["spo2_avg"] is None and result["available"] is True


class FakeUnofficial:
    """Stands in for the garminconnect session: records the paths it is asked for."""

    def __init__(self, payloads):
        self.payloads = payloads
        self.paths = []

    def connectapi(self, path, params=None):
        self.paths.append(path)
        return next(v for k, v in self.payloads.items() if path.startswith(k))


def test_cloudflare_500_falls_back_to_unofficial_and_says_so(monkeypatch):
    """Dec 2026: Garmin's Cloudflare returns an empty 500 to Fly. Same paths are then
    served by the unofficial session, tagged, and the Personal API is skipped for a while."""
    from src.garmin import tools as garmin_tools

    save_key()
    swaps = []

    def cloudflare(request):
        swaps.append(request.url.path)
        return httpx.Response(500, headers={"server": "cloudflare"})

    monkeypatch.setattr(personal, "_http", fakes.client(cloudflare))
    monkeypatch.setattr("src.http.time.sleep", fakes.no_sleep)
    fake = FakeUnofficial({"/hrv-service/hrv/": {"hrvSummary": {"status": "BALANCED"}}})
    monkeypatch.setattr(unofficial, "_call", lambda fn: fn(fake))

    result = garmin_tools._via_personal(lambda: official.hrv("2026-12-01"))()
    assert result["status"] == "BALANCED"
    assert result["garmin_route"] == "unofficial_fallback"
    assert "500" in result["fallback_reason"]
    assert fake.paths == ["/hrv-service/hrv/2026-12-01"]  # identical path, no mapping
    assert len(swaps) == 1  # a single attempt: Garmin caps token requests

    garmin_tools._via_personal(lambda: official.hrv("2026-12-02"))()
    assert len(swaps) == 1  # remembered: no new swap attempt during the hold
    assert personal.fallback_status()["active"] is True


def test_both_routes_failing_reports_both(monkeypatch):
    from src.garmin import tools as garmin_tools

    monkeypatch.setattr(personal, "_http", fakes.client(lambda r: httpx.Response(500)))
    monkeypatch.setattr("src.http.time.sleep", fakes.no_sleep)
    save_key()

    def broken(fn):
        raise unofficial.GarminAuthError(unofficial._AUTH_MSG)

    monkeypatch.setattr(unofficial, "_call", broken)
    with pytest.raises(RuntimeError, match="Personal API unavailable.*fallback also failed"):
        garmin_tools._via_personal(lambda: official.sleep("2026-12-01"))()


def test_status_probe_does_not_report_fallback_as_healthy(monkeypatch):
    from src import server

    monkeypatch.setattr(personal, "_http", fakes.client(lambda r: httpx.Response(500)))
    monkeypatch.setattr("src.http.time.sleep", fakes.no_sleep)
    save_key()
    assert server._check(server._personal_only(official.latest_activity)).startswith("error")
