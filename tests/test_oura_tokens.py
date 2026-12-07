"""Oura refresh: single-use refresh tokens, concurrent refreshes, crashes mid-refresh."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import httpx
import pytest

from src import storage
from src.oura import client as oura
from tests import fakes

ROOT = Path(__file__).resolve().parent.parent


def seed(expires_in: int = -10, access: str = "a0", refresh: str = "r0") -> None:
    storage.save_tokens(
        oura.TOKENS_KEY,
        {"access_token": access, "refresh_token": refresh,
         "expires_at": int(time.time()) + expires_in},
    )


class FakeOura:
    """Token endpoint that enforces single-use refresh tokens like Oura does."""

    def __init__(self, delay: float = 0.0):
        self.valid = {"r0"}
        self.calls = 0
        self.delay = delay
        self.lock = threading.Lock()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/oauth/token":
            form = dict(x.split("=") for x in request.content.decode().split("&"))
            with self.lock:
                self.calls += 1
                n = self.calls
                if form.get("refresh_token") not in self.valid:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                self.valid.discard(form["refresh_token"])
                self.valid.add(f"r{n}")
            time.sleep(self.delay)
            return httpx.Response(200, json={"access_token": f"a{n}", "refresh_token": f"r{n}",
                                             "expires_in": 86400, "token_type": "bearer"})
        auth = request.headers["Authorization"]
        if request.url.path.endswith("/personal_info"):
            return httpx.Response(200, json={"id": "me", "seen_with": auth})
        return httpx.Response(404)


@pytest.fixture
def fake(monkeypatch):
    server = FakeOura()
    monkeypatch.setattr(oura, "_http", fakes.client(server))
    return server


def test_valid_token_is_used_without_refresh(fake):
    seed(expires_in=3600)
    assert oura.access_token() == "a0"
    assert fake.calls == 0


def test_refresh_saves_new_pair_before_returning(fake):
    seed()
    token = oura.access_token()
    stored = storage.load_tokens(oura.TOKENS_KEY)
    assert token == "a1"
    assert stored["access_token"] == "a1" and stored["refresh_token"] == "r1"


def test_concurrent_refreshes_use_the_refresh_token_once(monkeypatch):
    server = FakeOura(delay=0.2)
    monkeypatch.setattr(oura, "_http", fakes.client(server))
    seed()
    results: list[str] = []
    threads = [threading.Thread(target=lambda: results.append(oura.access_token()))
               for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert server.calls == 1
    assert results == ["a1"] * 8


def test_failed_refresh_http_leaves_stored_pair_intact(monkeypatch):
    def boom(request):
        raise httpx.ConnectError("network down")

    monkeypatch.setattr(oura, "_http", fakes.client(boom))
    monkeypatch.setattr("src.http.time.sleep", fakes.no_sleep)
    seed()
    with pytest.raises(httpx.ConnectError):
        oura.access_token()
    assert storage.load_tokens(oura.TOKENS_KEY)["refresh_token"] == "r0"


def test_crash_while_saving_rolls_back(fake, monkeypatch):
    seed()

    def crash(self, data):
        raise RuntimeError("disk full")

    with monkeypatch.context() as m:
        m.setattr(storage.TokenTransaction, "save", crash)
        with pytest.raises(RuntimeError):
            oura.access_token()
    stored = storage.load_tokens(oura.TOKENS_KEY)
    assert stored["access_token"] == "a0" and stored["refresh_token"] == "r0"


def test_used_refresh_token_gives_reauth_message(fake):
    seed()
    fake.valid.clear()  # refresh token already consumed elsewhere
    with pytest.raises(oura.OuraAuthError, match="setup_oura_auth"):
        oura.access_token()


def test_process_killed_mid_refresh_leaves_db_usable(temp_db):
    """A process dies after Oura answered but before COMMIT: no half-written pair,
    no stuck lock, and the old pair is still there."""
    seed()
    script = textwrap.dedent(
        """
        import os, time
        from src.oura import client as oura
        def die(data):
            os._exit(9)
        oura._token_request = die
        oura.access_token()
        """
    )
    env = {**os.environ, "DATABASE_PATH": str(temp_db), "PYTHONPATH": str(ROOT)}
    proc = subprocess.run([sys.executable, "-c", script], env=env, cwd=ROOT, timeout=60)
    assert proc.returncode == 9
    stored = storage.load_tokens(oura.TOKENS_KEY)
    assert stored["refresh_token"] == "r0"
    with storage.token_transaction(oura.TOKENS_KEY) as txn:  # lock was released
        assert txn.load()["access_token"] == "a0"


def test_other_process_holding_the_lock_wins_and_we_reuse_its_token(fake, temp_db):
    """Another process rotates the pair while holding the SQLite write lock; we wait,
    re-read, and use its new token instead of spending our (now dead) refresh token."""
    seed()
    script = textwrap.dedent(
        """
        import time
        from src import storage
        with storage.token_transaction("oura") as txn:
            cur = txn.load()
            print("locked", flush=True)
            time.sleep(1.0)
            txn.save({**cur, "access_token": "other", "refresh_token": "r-other",
                      "expires_at": int(time.time()) + 86400})
        """
    )
    env = {**os.environ, "DATABASE_PATH": str(temp_db), "PYTHONPATH": str(ROOT)}
    proc = subprocess.Popen([sys.executable, "-c", script], env=env, cwd=ROOT,
                            stdout=subprocess.PIPE, text=True)
    assert proc.stdout.readline().strip() == "locked"
    assert oura.access_token() == "other"
    assert proc.wait(timeout=30) == 0
    assert fake.calls == 0


def test_401_forces_one_refresh_then_succeeds(monkeypatch):
    server = FakeOura()
    seen = []

    def handler(request):
        if request.url.path.startswith("/v2/") and request.headers["Authorization"] == \
                "Bearer a0":
            seen.append("401")
            return httpx.Response(401)
        return server(request)

    monkeypatch.setattr(oura, "_http", fakes.client(handler))
    seed(expires_in=3600)
    assert oura.get("/v2/usercollection/personal_info")["id"] == "me"
    assert seen == ["401"] and server.calls == 1


def test_403_explains_membership(monkeypatch):
    seed(expires_in=3600)
    monkeypatch.setattr(oura, "_http", fakes.client(lambda r: httpx.Response(403)))
    with pytest.raises(oura.OuraAuthError, match="membership"):
        oura.get("/v2/usercollection/daily_sleep")


def test_user_agent_is_sent(monkeypatch):
    seed(expires_in=3600)
    agents = []

    def handler(request):
        agents.append(request.headers.get("User-Agent"))
        return httpx.Response(200, json={"data": [], "next_token": None})

    monkeypatch.setattr(oura, "_http", fakes.client(handler))
    oura.collection("/v2/usercollection/tag", {})
    assert agents and agents[0].startswith("garmin-strava-mcp")
