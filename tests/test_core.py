"""Shared primitives: configuration, URL handling, and metrics."""

from __future__ import annotations

import os
import unittest
from unittest import mock

from collector.core.config import Settings
from collector.core.urls import canonical_url, with_query_params
from collector.observability.metrics import Metrics


class UrlTests(unittest.TestCase):
    def test_canonical_url_sorts_query_and_drops_fragment(self) -> None:
        url = "HTTP://Example.COM:8080/path?b=2&a=1&a=0#section"
        self.assertEqual(
            canonical_url(url),
            "http://example.com:8080/path?a=0&a=1&b=2",
        )

    def test_canonical_url_excludes_auth_parameters(self) -> None:
        url = "http://example.com/p?b=2&sig=abc&a=1&ts=123"
        self.assertEqual(
            canonical_url(url, exclude=("sig", "ts")),
            "http://example.com/p?a=1&b=2",
        )

    def test_with_query_params_replaces_existing_keys(self) -> None:
        url = "http://example.com/p?a=1&b=2"
        self.assertEqual(
            with_query_params(url, {"b": "3", "c": "4"}),
            "http://example.com/p?a=1&b=3&c=4",
        )

    def test_with_query_params_preserves_fragment(self) -> None:
        self.assertEqual(
            with_query_params("http://example.com/p#frag", {"a": "1"}),
            "http://example.com/p?a=1#frag",
        )


class SettingsTests(unittest.TestCase):
    def test_rejects_invalid_concurrency(self) -> None:
        with self.assertRaises(ValueError):
            Settings(concurrency=0)

    def test_rejects_invalid_rate(self) -> None:
        with self.assertRaises(ValueError):
            Settings(rate_per_second=0)

    def test_from_env_reads_overrides(self) -> None:
        env = {
            "COLLECTOR_CONCURRENCY": "8",
            "COLLECTOR_RATE_PER_SECOND": "12.5",
            "COLLECTOR_MAX_RETRIES": "5",
        }
        with mock.patch.dict(os.environ, env, clear=True):
            settings = Settings.from_env()
        self.assertEqual(settings.concurrency, 8)
        self.assertEqual(settings.rate_per_second, 12.5)
        self.assertEqual(settings.max_retries, 5)

    def test_from_env_rejects_non_numeric_values(self) -> None:
        with mock.patch.dict(
            os.environ, {"COLLECTOR_CONCURRENCY": "many"}, clear=True
        ):
            with self.assertRaises(ValueError):
                Settings.from_env()


class MetricsTests(unittest.TestCase):
    def test_counters_gauges_and_latencies(self) -> None:
        metrics = Metrics()
        metrics.incr("requests")
        metrics.incr("requests", 2)
        metrics.gauge("queue.depth", 3)
        with metrics.timed("latency"):
            pass

        snapshot = metrics.snapshot()
        self.assertEqual(snapshot["counters"]["requests"], 3)
        self.assertEqual(snapshot["gauges"]["queue.depth"], 3)
        self.assertEqual(snapshot["latencies"]["latency"]["count"], 1)
        self.assertIn("requests", metrics.report())


if __name__ == "__main__":
    unittest.main()
