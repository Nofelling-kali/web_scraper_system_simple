"""Engine contracts, dual-engine routing, fallback, and circuit breaker."""

from __future__ import annotations

import unittest

from collector.core.errors import (
    BrowserRequired,
    ChallengeRequired,
    EngineError,
    EngineUnavailable,
    FetchError,
)
from collector.core.models import Identity
from collector.engines.base import EngineResult
from collector.engines.breaker import CircuitBreaker
from collector.engines.browser import BrowserEngine, SimulatedBrowserBackend
from collector.engines.http import HttpEngine
from collector.engines.router import DualEngineRouter
from collector.fetch.client import FetchClient
from collector.fetch.limiter import TokenBucket
from collector.fetch.transport import Response, UrllibTransport
from collector.observability.metrics import Metrics
from collector.signing.mock import MockSigner
from demo.mock_server import start_server, stop_server

SECRET = "engine-test-secret"
IDENTITY = Identity(
    identity_id="identity-1",
    account_id="account-1",
    fingerprint_id="fingerprint-1",
)


def result(engine: str, payload: object | None = None) -> EngineResult:
    return EngineResult(
        engine=engine,
        status=200,
        url="http://example.com/p",
        payload=payload if payload is not None else {"ok": True},
        elapsed=0.001,
    )


class FakeEngine:
    def __init__(self, name: str, outcomes: list[object]) -> None:
        self.name = name
        self.outcomes = list(outcomes)
        self.calls: list[str] = []

    def fetch(self, url: str, *, identity: Identity | None = None) -> EngineResult:
        self.calls.append(url)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        assert isinstance(outcome, EngineResult)
        return outcome


class QueueTransport:
    def __init__(self, outcomes: list[object]) -> None:
        self.outcomes = list(outcomes)

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 5.0,
    ) -> Response:
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        assert isinstance(outcome, Response)
        return outcome


def response(
    status: int,
    body: bytes,
    url: str = "http://example.com/p",
    headers: dict[str, str] | None = None,
) -> Response:
    return Response(
        status=status,
        headers=headers or {},
        body=body,
        url=url,
        elapsed=0.0,
    )


class CircuitBreakerTests(unittest.TestCase):
    def test_validates_arguments(self) -> None:
        with self.assertRaises(ValueError):
            CircuitBreaker(failure_threshold=0)
        with self.assertRaises(ValueError):
            CircuitBreaker(recovery_timeout=0)

    def test_opens_after_threshold(self) -> None:
        now = {"t": 0.0}
        breaker = CircuitBreaker(
            failure_threshold=2, recovery_timeout=10.0, clock=lambda: now["t"]
        )
        self.assertTrue(breaker.allow())
        breaker.record_failure()
        self.assertEqual(breaker.state, "closed")
        self.assertTrue(breaker.allow())
        breaker.record_failure()
        self.assertEqual(breaker.state, "open")
        self.assertFalse(breaker.allow())

    def test_success_resets_failure_count(self) -> None:
        breaker = CircuitBreaker(failure_threshold=2, recovery_timeout=10.0)
        breaker.record_failure()
        breaker.record_success()
        breaker.record_failure()
        self.assertEqual(breaker.state, "closed")

    def test_half_open_probe_success_closes_breaker(self) -> None:
        now = {"t": 0.0}
        breaker = CircuitBreaker(
            failure_threshold=1, recovery_timeout=10.0, clock=lambda: now["t"]
        )
        breaker.record_failure()
        self.assertFalse(breaker.allow())
        now["t"] = 10.0
        self.assertEqual(breaker.state, "half_open")
        self.assertTrue(breaker.allow())
        breaker.record_success()
        self.assertEqual(breaker.state, "closed")

    def test_failed_probe_restarts_cooldown(self) -> None:
        now = {"t": 0.0}
        breaker = CircuitBreaker(
            failure_threshold=1, recovery_timeout=10.0, clock=lambda: now["t"]
        )
        breaker.record_failure()
        now["t"] = 10.0
        self.assertTrue(breaker.allow())
        breaker.record_failure()
        self.assertEqual(breaker.state, "open")
        now["t"] = 15.0
        self.assertFalse(breaker.allow())
        now["t"] = 20.0
        self.assertTrue(breaker.allow())


class HttpEngineTests(unittest.TestCase):
    def make_engine(self, outcomes: list[object]) -> HttpEngine:
        client = FetchClient(
            QueueTransport(outcomes),  # type: ignore[arg-type]
            MockSigner(SECRET),
            TokenBucket(10_000),
            max_retries=1,
            retry_base_delay=0.0,
            retry_max_delay=0.0,
        )
        return HttpEngine(client)

    def test_parses_json_success(self) -> None:
        engine = self.make_engine([response(200, b'{"user_id": "u1"}')])
        result_ = engine.fetch("http://example.com/p?user_id=u1")
        self.assertEqual(result_.engine, "http")
        self.assertEqual(result_.payload, {"user_id": "u1"})

    def test_403_challenge_marker_raises_challenge_required(self) -> None:
        engine = self.make_engine(
            [response(403, b'{"error": "challenge_required"}')]
        )
        with self.assertRaises(ChallengeRequired):
            engine.fetch("http://example.com/p?user_id=u1")

    def test_plain_403_is_not_a_challenge(self) -> None:
        engine = self.make_engine([response(403, b'{"error": "forbidden"}')])
        with self.assertRaises(FetchError):
            engine.fetch("http://example.com/p?user_id=u1")

    def test_invalid_json_raises_engine_error(self) -> None:
        engine = self.make_engine([response(200, b"not-json")])
        with self.assertRaises(EngineError) as caught:
            engine.fetch("http://example.com/p?user_id=u1")
        self.assertNotIsInstance(caught.exception, BrowserRequired)

    def test_html_content_type_raises_browser_required(self) -> None:
        engine = self.make_engine(
            [
                response(
                    200,
                    b"<!doctype html><html><canvas></canvas></html>",
                    headers={"Content-Type": "text/html; charset=utf-8"},
                )
            ]
        )
        with self.assertRaises(BrowserRequired) as caught:
            engine.fetch("http://example.com/p?user_id=u1")
        self.assertEqual(caught.exception.status, 200)
        self.assertEqual(caught.exception.reason, "html_shell")

    def test_html_body_without_content_type_raises_browser_required(self) -> None:
        engine = self.make_engine(
            [response(200, b"  <!DOCTYPE html>\n<html><body>shell</body></html>")]
        )
        with self.assertRaises(BrowserRequired):
            engine.fetch("http://example.com/p?user_id=u1")

    def test_json_content_type_with_html_body_stays_engine_error(self) -> None:
        engine = self.make_engine(
            [
                response(
                    200,
                    b"<html>broken upstream proxy page</html>",
                    headers={"Content-Type": "application/json"},
                )
            ]
        )
        with self.assertRaises(EngineError) as caught:
            engine.fetch("http://example.com/p?user_id=u1")
        self.assertNotIsInstance(caught.exception, BrowserRequired)


class BrowserEngineTests(unittest.TestCase):
    class Backend:
        def __init__(self, outcome: object) -> None:
            self.outcome = outcome

        def fetch_json(
            self, url: str, *, identity: Identity | None = None
        ) -> Response:
            if isinstance(self.outcome, Exception):
                raise self.outcome
            assert isinstance(self.outcome, Response)
            return self.outcome

    def test_wraps_backend_fetch_error(self) -> None:
        engine = BrowserEngine(self.Backend(FetchError("boom")))
        with self.assertRaises(EngineUnavailable):
            engine.fetch("http://example.com/p")

    def test_rejects_http_error_status(self) -> None:
        engine = BrowserEngine(self.Backend(response(500, b"{}")))
        with self.assertRaises(EngineUnavailable):
            engine.fetch("http://example.com/p")

    def test_rejects_invalid_json(self) -> None:
        engine = BrowserEngine(self.Backend(response(200, b"nope")))
        with self.assertRaises(EngineUnavailable):
            engine.fetch("http://example.com/p")

    def test_returns_browser_result(self) -> None:
        engine = BrowserEngine(self.Backend(response(200, b'{"ok": true}')))
        result_ = engine.fetch("http://example.com/p")
        self.assertEqual(result_.engine, "browser")
        self.assertEqual(result_.payload, {"ok": True})


class DualEngineRouterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.metrics = Metrics()

    def test_uses_fast_engine_when_healthy(self) -> None:
        fast = FakeEngine("http", [result("http")])
        fallback = FakeEngine("browser", [])
        router = DualEngineRouter(fast, fallback, metrics=self.metrics)  # type: ignore[arg-type]
        result_ = router.fetch("http://example.com/p", identity=IDENTITY)
        self.assertEqual(result_.engine, "http")
        self.assertEqual(len(fast.calls), 1)
        self.assertEqual(len(fallback.calls), 0)
        counters = self.metrics.snapshot()["counters"]
        self.assertEqual(counters.get("engine.http.success", 0), 1)
        self.assertEqual(counters.get("engine.fallback.used", 0), 0)

    def test_falls_back_on_challenge(self) -> None:
        fast = FakeEngine("http", [ChallengeRequired("challenged")])
        fallback = FakeEngine("browser", [result("browser")])
        router = DualEngineRouter(fast, fallback, metrics=self.metrics)  # type: ignore[arg-type]
        result_ = router.fetch("http://example.com/p", identity=IDENTITY)
        self.assertEqual(result_.engine, "browser")
        self.assertEqual(len(fast.calls), 1)
        self.assertEqual(len(fallback.calls), 1)
        counters = self.metrics.snapshot()["counters"]
        self.assertEqual(counters["engine.http.challenge"], 1)
        self.assertEqual(counters["engine.fallback.used"], 1)
        self.assertEqual(counters["engine.browser.success"], 1)

    def test_falls_back_on_html_browser_required(self) -> None:
        fast = FakeEngine("http", [BrowserRequired("html shell")])
        fallback = FakeEngine("browser", [result("browser")])
        router = DualEngineRouter(fast, fallback, metrics=self.metrics)  # type: ignore[arg-type]
        result_ = router.fetch("http://example.com/p", identity=IDENTITY)
        self.assertEqual(result_.engine, "browser")
        self.assertEqual(len(fast.calls), 1)
        self.assertEqual(len(fallback.calls), 1)
        counters = self.metrics.snapshot()["counters"]
        self.assertEqual(counters["engine.http.browser_required"], 1)
        self.assertEqual(counters.get("engine.http.challenge", 0), 0)
        self.assertEqual(counters["engine.fallback.used"], 1)
        self.assertEqual(counters["engine.browser.success"], 1)

    def test_declared_browser_requirement_bypasses_fast_engine(self) -> None:
        fast = FakeEngine("http", [])
        fallback = FakeEngine("browser", [result("browser")])
        router = DualEngineRouter(fast, fallback, metrics=self.metrics)  # type: ignore[arg-type]
        result_ = router.fetch(
            "http://example.com/p",
            identity=IDENTITY,
            requires_browser=True,
        )
        self.assertEqual(result_.engine, "browser")
        self.assertEqual(len(fast.calls), 0)
        self.assertEqual(len(fallback.calls), 1)
        counters = self.metrics.snapshot()["counters"]
        self.assertEqual(counters.get("engine.http.requests", 0), 0)
        self.assertEqual(counters["engine.http.bypassed"], 1)
        self.assertEqual(counters["engine.fallback.used"], 1)

    def test_breaker_counts_browser_required_as_fast_path_failure(self) -> None:
        now = {"t": 0.0}
        breaker = CircuitBreaker(
            failure_threshold=1, recovery_timeout=10.0, clock=lambda: now["t"]
        )
        fast = FakeEngine("http", [BrowserRequired("html shell")])
        fallback = FakeEngine(
            "browser", [result("browser"), result("browser")]
        )
        router = DualEngineRouter(
            fast, fallback, breaker=breaker, metrics=self.metrics  # type: ignore[arg-type]
        )
        self.assertEqual(
            router.fetch("http://example.com/p", identity=IDENTITY).engine,
            "browser",
        )
        self.assertEqual(breaker.state, "open")
        self.assertEqual(
            router.fetch("http://example.com/p", identity=IDENTITY).engine,
            "browser",
        )
        self.assertEqual(len(fast.calls), 1)
        self.assertEqual(
            self.metrics.snapshot()["counters"]["engine.http.short_circuit"], 1
        )

    def test_does_not_fall_back_on_non_challenge_error(self) -> None:
        fast = FakeEngine("http", [EngineError("bad json")])
        fallback = FakeEngine("browser", [result("browser")])
        router = DualEngineRouter(fast, fallback, metrics=self.metrics)  # type: ignore[arg-type]
        with self.assertRaises(EngineError):
            router.fetch("http://example.com/p", identity=IDENTITY)
        self.assertEqual(len(fallback.calls), 0)
        self.assertEqual(
            self.metrics.snapshot()["counters"].get(
                "engine.browser.requests", 0
            ),
            0,
        )

    def test_open_breaker_short_circuits_fast_engine(self) -> None:
        now = {"t": 0.0}
        breaker = CircuitBreaker(
            failure_threshold=2, recovery_timeout=10.0, clock=lambda: now["t"]
        )
        fast = FakeEngine(
            "http", [ChallengeRequired("one"), ChallengeRequired("two")]
        )
        fallback = FakeEngine(
            "browser", [result("browser"), result("browser"), result("browser")]
        )
        router = DualEngineRouter(
            fast, fallback, breaker=breaker, metrics=self.metrics  # type: ignore[arg-type]
        )
        for _ in range(2):
            self.assertEqual(
                router.fetch("http://example.com/p", identity=IDENTITY).engine,
                "browser",
            )
        self.assertEqual(breaker.state, "open")

        # Third call skips the fast engine entirely.
        self.assertEqual(
            router.fetch("http://example.com/p", identity=IDENTITY).engine,
            "browser",
        )
        self.assertEqual(len(fast.calls), 2)
        counters = self.metrics.snapshot()["counters"]
        self.assertEqual(counters["engine.http.short_circuit"], 1)
        self.assertEqual(counters["engine.fallback.used"], 3)

        # After cooldown the probe succeeds and the breaker closes.
        now["t"] = 10.0
        fast.outcomes.append(result("http"))
        self.assertEqual(
            router.fetch("http://example.com/p", identity=IDENTITY).engine,
            "http",
        )
        self.assertEqual(breaker.state, "closed")

    def test_fallback_failure_is_counted_and_raised(self) -> None:
        fast = FakeEngine("http", [ChallengeRequired("challenged")])
        fallback = FakeEngine("browser", [EngineUnavailable("browser down")])
        router = DualEngineRouter(fast, fallback, metrics=self.metrics)  # type: ignore[arg-type]
        with self.assertRaises(EngineUnavailable):
            router.fetch("http://example.com/p", identity=IDENTITY)
        counters = self.metrics.snapshot()["counters"]
        self.assertEqual(counters.get("engine.browser.requests", 0), 1)
        self.assertEqual(counters.get("engine.browser.error", 0), 1)
        self.assertEqual(counters.get("engine.browser.success", 0), 0)


class SimulatedBrowserIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server, self.thread, self.base_url = start_server(SECRET)
        self.signer = MockSigner(SECRET)
        self.client = FetchClient(
            UrllibTransport(),
            self.signer,
            TokenBucket(10_000),
            max_retries=1,
            timeout=5.0,
        )

    def tearDown(self) -> None:
        stop_server(self.server, self.thread)

    def test_plain_user_succeeds_on_fast_engine(self) -> None:
        engine = HttpEngine(self.client)
        result_ = engine.fetch(
            f"{self.base_url}/api/profile?user_id=u1001", identity=IDENTITY
        )
        self.assertEqual(result_.payload["user_id"], "u1001")

    def test_protected_user_challenges_fast_engine(self) -> None:
        engine = HttpEngine(self.client)
        with self.assertRaises(ChallengeRequired):
            engine.fetch(
                f"{self.base_url}/api/profile?user_id=u1004", identity=IDENTITY
            )

    def test_browser_engine_satisfies_protected_user(self) -> None:
        backend = SimulatedBrowserBackend(self.signer, startup_delay=0.0)
        engine = BrowserEngine(backend)
        result_ = engine.fetch(
            f"{self.base_url}/api/profile?user_id=u1004", identity=IDENTITY
        )
        self.assertEqual(result_.engine, "browser")
        self.assertEqual(result_.payload["user_id"], "u1004")

    def test_router_falls_back_end_to_end(self) -> None:
        metrics = Metrics()
        router = DualEngineRouter(
            HttpEngine(self.client),
            BrowserEngine(SimulatedBrowserBackend(self.signer, startup_delay=0.0)),
            metrics=metrics,
        )
        result_ = router.fetch(
            f"{self.base_url}/api/profile?user_id=u1006", identity=IDENTITY
        )
        self.assertEqual(result_.engine, "browser")
        counters = metrics.snapshot()["counters"]
        self.assertEqual(counters["engine.http.challenge"], 1)
        self.assertEqual(counters["engine.fallback.used"], 1)

    def test_simulated_backend_cannot_render_canvas_page(self) -> None:
        backend = SimulatedBrowserBackend(self.signer, startup_delay=0.0)
        engine = BrowserEngine(backend)
        with self.assertRaises(EngineUnavailable):
            engine.fetch(
                f"{self.base_url}/api/profile?user_id=u1007",
                identity=IDENTITY,
            )


if __name__ == "__main__":
    unittest.main()
