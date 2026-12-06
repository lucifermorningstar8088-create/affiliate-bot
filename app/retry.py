"""Retry helpers with exponential backoff.

Only transient failures are retried. Authentication and validation failures are
surfaced immediately so the daily report shows the real problem.
"""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable
from typing import TypeVar

import httpx

log = logging.getLogger(__name__)

T = TypeVar("T")

RETRYABLE_STATUS = {408, 425, 429, 500, 502, 503, 504}


class RetryExhausted(RuntimeError):
    pass


class TransientError(RuntimeError):
    """A failure that is safe to retry."""


def is_retryable_http(exc: Exception) -> bool:
    if isinstance(exc, (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError)):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code in RETRYABLE_STATUS
    return False


def retry_delay(attempt: int, base: float, maximum: float = 120.0) -> float:
    delay = min(maximum, base * (2 ** max(0, attempt - 1)))
    return delay * (0.7 + random.random() * 0.6)


def retry_call(
    operation: Callable[[], T],
    *,
    attempts: int = 4,
    base_seconds: float = 2.0,
    max_seconds: float = 120.0,
    retry_on: Callable[[Exception], bool] = is_retryable_http,
    description: str = "operation",
) -> T:
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return operation()
        except Exception as exc:  # noqa: BLE001 - classified below
            last_error = exc
            if attempt >= attempts or not retry_on(exc):
                raise
            delay = retry_delay(attempt, base_seconds, max_seconds)
            log.warning(
                "%s failed (%s). Retry %s/%s in %.1fs",
                description,
                type(exc).__name__,
                attempt,
                attempts - 1,
                delay,
            )
            time.sleep(delay)
    raise RetryExhausted(f"{description} failed after {attempts} attempts") from last_error


def response_error_message(response: httpx.Response, limit: int = 300) -> str:
    """Extract a short, non-secret error message from an HTTP response."""
    try:
        payload = response.json()
        if isinstance(payload, dict):
            error = payload.get("error")
            if isinstance(error, dict):
                message = error.get("message") or error.get("error_user_msg")
            else:
                message = error or payload.get("message")
            if message:
                return str(message)[:limit]
    except ValueError:
        pass
    return (response.text or response.reason_phrase or "HTTP error")[:limit]
