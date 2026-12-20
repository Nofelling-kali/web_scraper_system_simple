"""A thread-safe token bucket used as a client-side rate limiter."""

from __future__ import annotations

import threading
import time


class TokenBucket:
    """Classic token bucket.

    ``rate_per_second`` tokens are added per second, up to ``capacity``.
    ``acquire`` blocks until the requested number of tokens is available and
    returns the number of seconds spent waiting.
    """

    def __init__(
        self,
        rate_per_second: float,
        capacity: float | None = None,
    ) -> None:
        if rate_per_second <= 0:
            raise ValueError("rate_per_second must be > 0")
        self.rate_per_second = float(rate_per_second)
        self.capacity = float(
            capacity if capacity is not None else max(1.0, rate_per_second)
        )
        if self.capacity <= 0:
            raise ValueError("capacity must be > 0")
        self._tokens = self.capacity
        self._updated_at = time.monotonic()
        self._lock = threading.Lock()

    def acquire(self, tokens: float = 1.0) -> float:
        if tokens <= 0:
            return 0.0
        if tokens > self.capacity:
            raise ValueError("cannot acquire more tokens than capacity")

        waited = 0.0
        while True:
            with self._lock:
                now = time.monotonic()
                elapsed = now - self._updated_at
                self._updated_at = now
                self._tokens = min(
                    self.capacity,
                    self._tokens + elapsed * self.rate_per_second,
                )
                if self._tokens >= tokens:
                    self._tokens -= tokens
                    return waited
                missing = tokens - self._tokens
                sleep_for = missing / self.rate_per_second

            time.sleep(sleep_for)
            waited += sleep_for
