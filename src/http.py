"""One shared HTTP retry helper for Oura, Strava and the Garmin Personal API.

Retries 429 and 5xx responses and transport errors with exponential backoff.
A ``Retry-After`` header (integer seconds or HTTP date) always wins over the
computed backoff. If the server asks us to wait longer than ``max_wait_s`` we
stop and raise ``RateLimited`` instead of blocking a chat request for minutes.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

RETRY_STATUSES = {429, 500, 502, 503, 504}
USER_AGENT = "garmin-strava-mcp/0.2 (personal single-user server)"


class RateLimited(RuntimeError):
    """Upstream asked us to slow down for longer than we are willing to wait."""

    def __init__(self, service: str, retry_after_s: float | None):
        self.service = service
        self.retry_after_s = retry_after_s
        wait = f" Retry after about {int(retry_after_s)} s." if retry_after_s else ""
        super().__init__(
            f"{service} API rate limit reached.{wait} Cached results remain available."
        )


def retry_after_seconds(response: httpx.Response) -> float | None:
    value = response.headers.get("Retry-After")
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    return max(0.0, when.timestamp() - time.time())


def request(
    method: str,
    url: str,
    *,
    service: str,
    client: httpx.Client | None = None,
    max_attempts: int = 4,
    base_delay_s: float = 1.0,
    max_wait_s: float = 20.0,
    sleep: Callable[[float], None] = time.sleep,
    **kwargs: Any,
) -> httpx.Response:
    """Send a request, retrying 429/5xx/transport errors. Returns the final response.

    Non-retryable statuses (4xx other than 429) are returned to the caller to
    interpret. A 429 that is still failing after the last attempt raises
    ``RateLimited``; a 5xx after the last attempt is returned as-is.
    """
    headers = {"User-Agent": USER_AGENT, **(kwargs.pop("headers", None) or {})}
    sender = client.request if client is not None else httpx.request
    kwargs.setdefault("timeout", 30)
    for attempt in range(1, max_attempts + 1):
        try:
            response = sender(method, url, headers=headers, **kwargs)
        except httpx.TransportError:
            if attempt == max_attempts:
                raise
            sleep(_backoff(attempt, base_delay_s))
            continue
        if response.status_code not in RETRY_STATUSES:
            return response
        hinted = retry_after_seconds(response)
        last = attempt == max_attempts
        if response.status_code == 429 and (last or (hinted is not None and hinted > max_wait_s)):
            raise RateLimited(service, hinted)
        if last:
            return response
        sleep(hinted if hinted is not None else _backoff(attempt, base_delay_s))
    raise AssertionError("unreachable")


def _backoff(attempt: int, base: float) -> float:
    return base * (2 ** (attempt - 1)) + random.uniform(0, base / 2)
