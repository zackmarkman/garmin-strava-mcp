"""Offline test setup: throwaway DB, generated Fernet key, fixed local timezone.

No test touches the network; HTTP is served by httpx.MockTransport fakes.
"""

from __future__ import annotations

import os

import pytest
from cryptography.fernet import Fernet

os.environ.setdefault("FERNET_KEY", Fernet.generate_key().decode())
os.environ.setdefault("SERVER_TOKEN", "test-token")
os.environ.setdefault("OURA_CLIENT_ID", "test-client")
os.environ.setdefault("OURA_CLIENT_SECRET", "test-secret")
os.environ.setdefault("STRAVA_CLIENT_ID", "1")
os.environ.setdefault("STRAVA_CLIENT_SECRET", "test-secret")
os.environ["LOCAL_TIMEZONE"] = "America/New_York"
os.environ.pop("GARMIN_PERSONAL_API_KEY", None)


@pytest.fixture(autouse=True)
def temp_db(tmp_path, monkeypatch):
    path = tmp_path / "test.db"
    monkeypatch.setenv("DATABASE_PATH", str(path))
    return path


@pytest.fixture(autouse=True)
def reset_garmin_fallback():
    from src.garmin import personal

    personal._unreachable.update(until=0.0, reason=None)
    yield
    personal._unreachable.update(until=0.0, reason=None)
