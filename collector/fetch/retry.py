"""Retry policy with exponential backoff and jitter.

Only ``RetryableFetchError`` is retried. Everything else is a programming or
contract error and should surface immediately.
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from typing import TypeVar

from collector.core.errors import RetryableFetchError

T = TypeVar("T")


def retry_call(
    fn: Callable[[], T],
    *,
    attempts: int = 3,
    base_delay: float = 0.1,
    max_delay: float = 2.0,
    jitter: float = 0.2,
    sleep: Callable[[float], None] = time.sleep,
    on_retry: Callable[[int, RetryableFetchError, float], None] | None = None,
) -> T:
    """Call ``fn`` until it succeeds or ``attempts`` is exhausted."""

    if attempts < 1:
        raise ValueError("attempts must be >= 1")

    last_error: RetryableFetchError | None = None
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except RetryableFetchError as exc:
            last_error = exc
            if attempt >= attempts:
                break

            if exc.retry_after is not None:
                delay = max(0.0, float(exc.retry_after))
            else:
                delay = min(max_delay, base_delay * (2 ** (attempt - 1)))
                if jitter:
                    delay *= random.uniform(1.0 - jitter, 1.0 + jitter)

            if on_retry is not None:
                on_retry(attempt, exc, delay)
            sleep(delay)

    if last_error is None:  # pragma: no cover - defensive
        raise RuntimeError("retry_call exhausted without an error")
    raise last_error
