"""SQLite-backed storage for encrypted OAuth tokens and cached responses.

Two logical stores share one DB file:
- `tokens` (key, ciphertext) — Fernet-encrypted JSON blobs for Garmin/Strava
- `cache`  (key, value_json, expires_at) — see src/cache.py
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import closing, contextmanager
from typing import Any

from cryptography.fernet import Fernet

from . import config

_lock = threading.Lock()
# Separate lock so a slow token refresh never blocks unrelated token reads.
_txn_lock = threading.Lock()
_schema = """
CREATE TABLE IF NOT EXISTS tokens (
    key        TEXT PRIMARY KEY,
    ciphertext BLOB NOT NULL,
    updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS cache (
    key        TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cache_expires ON cache(expires_at);
"""


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.database_path(), isolation_level=None, timeout=60)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(_schema)
    return conn


def _fernet() -> Fernet:
    return Fernet(config.fernet_key())


def save_tokens(key: str, data: dict[str, Any]) -> None:
    blob = _fernet().encrypt(json.dumps(data).encode())
    with _lock, closing(_connect()) as conn:
        conn.execute(
            "INSERT INTO tokens(key, ciphertext, updated_at) VALUES(?, ?, strftime('%s','now')) "
            "ON CONFLICT(key) DO UPDATE SET ciphertext=excluded.ciphertext, "
            "updated_at=excluded.updated_at",
            (key, blob),
        )


def load_tokens(key: str) -> dict[str, Any] | None:
    with _lock, closing(_connect()) as conn:
        row = conn.execute("SELECT ciphertext FROM tokens WHERE key=?", (key,)).fetchone()
    if row is None:
        return None
    return json.loads(_fernet().decrypt(row[0]).decode())


def clear_tokens(key: str) -> None:
    with _lock, closing(_connect()) as conn:
        conn.execute("DELETE FROM tokens WHERE key=?", (key,))


class TokenTransaction:
    """Read and write one token key inside a single write-locked SQLite transaction."""

    def __init__(self, conn: sqlite3.Connection, key: str):
        self._conn = conn
        self._key = key

    def load(self) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT ciphertext FROM tokens WHERE key=?", (self._key,)
        ).fetchone()
        return None if row is None else json.loads(_fernet().decrypt(row[0]).decode())

    def save(self, data: dict[str, Any]) -> None:
        blob = _fernet().encrypt(json.dumps(data).encode())
        self._conn.execute(
            "INSERT INTO tokens(key, ciphertext, updated_at) VALUES(?, ?, strftime('%s','now')) "
            "ON CONFLICT(key) DO UPDATE SET ciphertext=excluded.ciphertext, "
            "updated_at=excluded.updated_at",
            (self._key, blob),
        )


@contextmanager
def token_transaction(key: str) -> Iterator[TokenTransaction]:
    """Exclusive read-modify-write of one token, safe across threads and processes.

    ``BEGIN IMMEDIATE`` takes SQLite's write lock up front, so a second process
    (for example a ``fly ssh console`` script) blocks until we commit. Any
    exception rolls the whole transaction back, so a crash can never leave a
    half-written token pair behind.
    """
    with _txn_lock, closing(_connect()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield TokenTransaction(conn, key)
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
