"""Dual-engine router: fast HTTP path with browser fallback.

Policy (explicit on purpose):

* Try the fast engine first, unless the target declares that it needs a
  browser or the fast-path circuit breaker is open.
* Fall back **only** on explicit browser-demand signals: ``ChallengeRequired``
  (403 challenge) and ``BrowserRequired`` (2xx HTML/render shell). Transient
  network errors are already retried by ``FetchClient``; signing errors, 401s,
  429/5xx exhaustion, and malformed JSON contracts are bugs or noise and must
  surface instead of silently consuming browser capacity.
* Record per-engine metrics so the fallback rate is visible and alertable.
"""

from __future__ import annotations

import time

from collector.core.errors import BrowserRequired, ChallengeRequired
from collector.core.models import Identity
from collector.engines.base import Engine, EngineResult
from collector.engines.breaker import CircuitBreaker
from collector.observability.metrics import Metrics


class DualEngineRouter:
    def __init__(
        self,
        fast: Engine,
        fallback: Engine,
        *,
        metrics: Metrics | None = None,
        breaker: CircuitBreaker | None = None,
    ) -> None:
        self._fast = fast
        self._fallback = fallback
        self._metrics = metrics or Metrics()
        self._breaker = breaker

    def fetch(
        self,
        url: str,
        *,
        identity: Identity | None = None,
        requires_browser: bool = False,
    ) -> EngineResult:
        if requires_browser:
            self._metrics.incr("engine.http.bypassed")
        elif self._breaker is None or self._breaker.allow():
            self._metrics.incr("engine.http.requests")
            started = time.perf_counter()
            try:
                result = self._fast.fetch(url, identity=identity)
            except ChallengeRequired:
                self._metrics.incr("engine.http.challenge")
                self._record_failure()
            except BrowserRequired:
                self._metrics.incr("engine.http.browser_required")
                self._record_failure()
            except Exception:
                self._metrics.incr("engine.http.error")
                self._record_failure()
                raise
            else:
                self._metrics.incr("engine.http.success")
                self._metrics.observe(
                    "engine.http.latency", time.perf_counter() - started
                )
                if self._breaker is not None:
                    self._breaker.record_success()
                return result
        else:
            self._metrics.incr("engine.http.short_circuit")

        self._metrics.incr("engine.fallback.used")
        self._metrics.incr("engine.browser.requests")
        started = time.perf_counter()
        try:
            result = self._fallback.fetch(url, identity=identity)
        except Exception:
            self._metrics.incr("engine.browser.error")
            raise
        self._metrics.incr("engine.browser.success")
        self._metrics.observe(
            "engine.browser.latency", time.perf_counter() - started
        )
        return result

    def _record_failure(self) -> None:
        if self._breaker is not None:
            self._breaker.record_failure()
