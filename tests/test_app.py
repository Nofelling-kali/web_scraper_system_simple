"""Composition-root tests: CollectorApp with real local adapters."""

from __future__ import annotations

import tempfile
import unittest

from collector.app import CollectorApp
from collector.business import ProfileTarget
from collector.core.errors import BindingConflict
from collector.core.models import Identity
from collector.storage.jsonl import JsonlStore
from collector.storage.sqlite import SqliteStore
from demo.mock_server import start_server, stop_server

SECRET = "app-test-secret"


class CollectorAppTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server, self.thread, self.base_url = start_server(SECRET)

    def tearDown(self) -> None:
        stop_server(self.server, self.thread)

    def test_runs_against_jsonl_store(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir:
            store = JsonlStore(tempdir)
            with CollectorApp(
                base_url=self.base_url,
                storage=store,
                secret=SECRET,
                concurrency=2,
                rate_per_second=10_000,
                browser_startup=0.0,
            ) as app:
                tasks = app.run(["u1001", "u1004"])
                summary = app.summary(tasks)

            task_summary = summary["tasks"]
            assert isinstance(task_summary, dict)
            self.assertEqual(task_summary["total"], 2)
            self.assertEqual(task_summary["succeeded"], 2)
            storage_summary = summary["storage"]
            assert isinstance(storage_summary, dict)
            self.assertEqual(storage_summary["raw"], 2)
            self.assertEqual(storage_summary["clean"], 2)
            self.assertEqual(len(storage_summary["sample"]), 2)
            metrics = summary["metrics"]
            assert isinstance(metrics, dict)
            counters = metrics["counters"]
            assert isinstance(counters, dict)
            self.assertEqual(counters["engine.fallback.used"], 1)
            engines = {item["target"]: item["engine"] for item in task_summary["items"]}  # type: ignore[index]
            self.assertEqual(engines, {"u1001": "http", "u1004": "browser"})

    def test_declared_browser_target_bypasses_http_path(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir:
            store = JsonlStore(tempdir)
            target = ProfileTarget(
                self.base_url,
                browser_required_targets=frozenset({"u1001"}),
            )
            with CollectorApp(
                base_url=self.base_url,
                storage=store,
                secret=SECRET,
                concurrency=1,
                rate_per_second=10_000,
                browser_startup=0.0,
                target=target,
            ) as app:
                tasks = app.run(["u1001"])
                summary = app.summary(tasks)

            task_summary = summary["tasks"]
            assert isinstance(task_summary, dict)
            items = task_summary["items"]
            assert isinstance(items, list)
            self.assertEqual(items[0]["engine"], "browser")
            metrics = summary["metrics"]
            assert isinstance(metrics, dict)
            counters = metrics["counters"]
            assert isinstance(counters, dict)
            self.assertEqual(counters.get("engine.http.requests", 0), 0)
            self.assertEqual(counters["engine.http.bypassed"], 1)
            self.assertEqual(counters["engine.fallback.used"], 1)
            self.assertEqual(counters["engine.browser.success"], 1)

    def test_rejects_unknown_browser_backend_before_start(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir:
            store = SqliteStore(tempdir + "/app.db")
            try:
                with self.assertRaises(ValueError):
                    CollectorApp(
                        base_url=self.base_url,
                        storage=store,
                        secret=SECRET,
                        browser_backend="unknown",
                    )
            finally:
                store.close()

    def test_rejects_identity_binding_conflict_before_start(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir:
            store = SqliteStore(tempdir + "/app.db")
            try:
                identities = [
                    Identity("identity-1", "account-1", "fp-1", "socks5://127.0.0.1:19001"),
                    Identity("identity-2", "account-1", "fp-2", "socks5://127.0.0.1:19002"),
                ]
                with self.assertRaises(BindingConflict):
                    CollectorApp(
                        base_url=self.base_url,
                        storage=store,
                        secret=SECRET,
                        identities=identities,
                    )
            finally:
                store.close()

    def test_close_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir:
            store = SqliteStore(tempdir + "/app.db")
            app = CollectorApp(
                base_url=self.base_url,
                storage=store,
                secret=SECRET,
                concurrency=1,
                rate_per_second=10_000,
                browser_startup=0.0,
            )
            app.close()
            app.close()


if __name__ == "__main__":
    unittest.main()
