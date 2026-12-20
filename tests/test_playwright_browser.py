"""Optional Playwright Chromium backend: unit checks + real-browser tests.

The integration tests skip automatically when Playwright or a launchable
Chromium/Chrome/Edge is unavailable, so the default zero-dependency test run
and CI stay green. When available, they exercise the real Canvas switching
flow against the local mock site only.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from unittest import mock

from collector.app import CollectorApp
from collector.core.errors import EngineUnavailable, FetchError
from collector.core.models import Identity
from collector.engines import (
    BrowserEngine,
    DualEngineRouter,
    HttpEngine,
    PlaywrightChromiumBackend,
)
from collector.engines.playwright_browser import _load_playwright
from collector.fetch.client import FetchClient
from collector.fetch.limiter import TokenBucket
from collector.fetch.transport import Response, UrllibTransport
from collector.observability.metrics import Metrics
from collector.signing.mock import MockSigner
from collector.storage.jsonl import JsonlStore
from demo.mock_server import start_server, stop_server

SECRET = "playwright-test-secret"
IDENTITY = Identity(
    identity_id="pw-identity-1",
    account_id="pw-account-1",
    fingerprint_id="pw-fingerprint-1",
)


class RejectingTransport:
    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 5.0,
    ) -> Response:
        return Response(
            status=503,
            headers={},
            body=b'{"error": "unavailable"}',
            url=url,
            elapsed=0.0,
        )


class PlaywrightBackendUnitTests(unittest.TestCase):
    def test_validates_constructor_options(self) -> None:
        with self.assertRaises(ValueError):
            PlaywrightChromiumBackend(MockSigner(SECRET), timeout=0)
        with self.assertRaises(ValueError):
            PlaywrightChromiumBackend(
                MockSigner(SECRET), channel="chrome", executable_path="x"
            )
        with self.assertRaises(ValueError):
            PlaywrightChromiumBackend(MockSigner(SECRET), ready_expression=" ")
        with self.assertRaises(ValueError):
            PlaywrightChromiumBackend(MockSigner(SECRET), result_expression=" ")

    def test_missing_playwright_has_actionable_error(self) -> None:
        with mock.patch.dict(
            sys.modules, {"playwright": None, "playwright.sync_api": None}
        ):
            with self.assertRaises(EngineUnavailable) as caught:
                _load_playwright()
        self.assertIn("pip install -e", str(caught.exception))
        self.assertIn("playwright install chromium", str(caught.exception))

    def test_bootstrap_failure_surfaces_before_browser_import(self) -> None:
        backend = PlaywrightChromiumBackend(
            MockSigner(SECRET),
            transport=RejectingTransport(),
            timeout=1.0,
        )
        with self.assertRaises(FetchError):
            backend.fetch_json(
                "http://127.0.0.1:9/api/profile?user_id=u1007",
                identity=IDENTITY,
            )


def _find_launch_options() -> dict[str, str] | None:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return None
    candidates: tuple[dict[str, str], ...] = (
        {},
        {"channel": "chrome"},
        {"channel": "msedge"},
    )
    for options in candidates:
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(
                    headless=True, **options
                )
                browser.close()
            return options
        except Exception:
            continue
    return None


class PlaywrightChromiumIntegrationTests(unittest.TestCase):
    launch_options: dict[str, str]
    server: object
    thread: object
    base_url: str
    channel: str | None

    @classmethod
    def setUpClass(cls) -> None:
        options = _find_launch_options()
        if options is None:
            raise unittest.SkipTest(
                "Playwright and a launchable Chromium/Chrome/Edge are required"
            )
        cls.launch_options = options
        cls.channel = options.get("channel")
        server_info = start_server(SECRET)
        cls.server, cls.thread, cls.base_url = server_info

    @classmethod
    def tearDownClass(cls) -> None:
        stop_server(cls.server, cls.thread)  # type: ignore[arg-type]

    def _backend(self) -> PlaywrightChromiumBackend:
        return PlaywrightChromiumBackend(
            MockSigner(SECRET),
            timeout=20.0,
            **self.launch_options,
        )

    def _router(self, metrics: Metrics) -> DualEngineRouter:
        client = FetchClient(
            UrllibTransport(),
            MockSigner(SECRET),
            TokenBucket(10_000),
            max_retries=1,
            timeout=5.0,
        )
        return DualEngineRouter(
            HttpEngine(client),
            BrowserEngine(self._backend()),
            metrics=metrics,
        )

    def test_real_chromium_renders_canvas_page_via_router(self) -> None:
        metrics = Metrics()
        router = self._router(metrics)
        result = router.fetch(
            f"{self.base_url}/api/profile?user_id=u1007",
            identity=IDENTITY,
        )
        self.assertEqual(result.engine, "browser")
        self.assertEqual(result.payload["user_id"], "u1007")
        self.assertEqual(result.payload["nickname"], "Grace")
        self.assertEqual(result.payload["rendered_with"], "canvas")
        counters = metrics.snapshot()["counters"]
        self.assertEqual(counters["engine.http.browser_required"], 1)
        self.assertEqual(counters.get("engine.http.challenge", 0), 0)
        self.assertEqual(counters["engine.fallback.used"], 1)
        self.assertEqual(counters["engine.browser.success"], 1)

    def test_real_chromium_completes_session_challenge_via_router(self) -> None:
        metrics = Metrics()
        router = self._router(metrics)
        result = router.fetch(
            f"{self.base_url}/api/profile?user_id=u1004",
            identity=IDENTITY,
        )
        self.assertEqual(result.engine, "browser")
        self.assertEqual(result.payload["user_id"], "u1004")
        self.assertEqual(result.payload["nickname"], "Dave")
        counters = metrics.snapshot()["counters"]
        self.assertEqual(counters["engine.http.challenge"], 1)
        self.assertEqual(
            counters.get("engine.http.browser_required", 0), 0
        )
        self.assertEqual(counters["engine.fallback.used"], 1)
        self.assertEqual(counters["engine.browser.success"], 1)

    def test_collector_app_records_canvas_provenance(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir:
            store = JsonlStore(tempdir)
            with CollectorApp(
                base_url=self.base_url,
                storage=store,
                secret=SECRET,
                concurrency=1,
                rate_per_second=10_000,
                browser_backend="playwright",
                browser_channel=self.channel,
                browser_timeout=20.0,
            ) as app:
                tasks = app.run(["u1007"])
                summary = app.summary(tasks)

        task_summary = summary["tasks"]
        assert isinstance(task_summary, dict)
        self.assertEqual(task_summary["succeeded"], 1)
        items = task_summary["items"]
        assert isinstance(items, list)
        self.assertEqual(items[0]["engine"], "browser")
        storage = summary["storage"]
        assert isinstance(storage, dict)
        self.assertEqual(storage["raw"], 1)
        self.assertEqual(storage["clean"], 1)
        sample = storage["sample"]
        assert isinstance(sample, list)
        self.assertEqual(sample[0]["user_id"], "u1007")
        self.assertEqual(sample[0]["nickname"], "Grace")
        metrics = summary["metrics"]
        assert isinstance(metrics, dict)
        counters = metrics["counters"]
        assert isinstance(counters, dict)
        self.assertEqual(counters["engine.http.browser_required"], 1)
        self.assertEqual(counters["engine.fallback.used"], 1)
        self.assertEqual(counters["engine.browser.success"], 1)


if __name__ == "__main__":
    unittest.main()
