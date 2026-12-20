"""A small circuit breaker for the fast engine.

After ``failure_threshold`` consecutive failures the fast engine is skipped
for ``recovery_timeout`` seconds, so challenged traffic goes straight to the
fallback instead of paying a wasted round trip on every task. Once the
cooldown elapses one probe is allowed through: success closes the breaker,
failure re-opens it.

The implementation is deliberately small. In half-open state concurrent
callers may all probe; that is acceptable for this MVP and documented rather
than hidden.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable


class CircuitBreaker:
    def __init__(
        self,
        *,
        failure_threshold: int = 3,
        recovery_timeout: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be >= 1")
        if recovery_timeout <= 0:
            raise ValueError("recovery_timeout must be > 0")
        self._failure_threshold = failure_threshold
        self._recovery_timeout = recovery_timeout
        self._clock = clock
        self._lock = threading.Lock()
        self._failures = 0
        self._opened_at: float | None = None

    @property
    def state(self) -> str:
        with self._lock:
            if self._opened_at is None:
                return "closed"
            if self._clock() - self._opened_at >= self._recovery_timeout:
                return "half_open"
            return "open"

    def allow(self) -> bool:
        """Return True when the fast engine may be attempted."""

        with self._lock:
            if self._opened_at is None:
                return True
            return self._clock() - self._opened_at >= self._recovery_timeout

    def record_success(self) -> None:
        with self._lock:
            self._failures = 0
            self._opened_at = None

    def record_failure(self) -> None:
        with self._lock:
            self._failures += 1
            if self._opened_at is not None:
                # A failed half-open probe restarts the cooldown.
                self._opened_at = self._clock()
            elif self._failures >= self._failure_threshold:
                self._opened_at = self._clock()
