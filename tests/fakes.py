"""Small helpers for recorded/fake HTTP responses."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable

import httpx


def fake_jwt(exp: int = 4_000_000_000) -> str:
    def part(obj):
        return base64.urlsafe_b64encode(json.dumps(obj).encode()).decode().rstrip("=")

    return f"{part({'alg': 'none'})}.{part({'exp': exp})}.sig"


def client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def no_sleep(_seconds: float) -> None:
    return None
