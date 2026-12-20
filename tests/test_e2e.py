"""End-to-end: mock site, dual-engine routing, governance, and storage."""

from __future__ import annotations

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from collector.core.urls import with_query_params
from collector.fetch.transport import UrllibTransport
from collector.signing.mock import MockSigner
from demo.mock_server import start_server, stop_server
from demo.run_demo import main

SECRET = "demo-secret-change-me"


class EndToEndTests(unittest.TestCase):
    def _run_demo(self, *extra_args: str) -> tuple[int, dict]:
        with tempfile.TemporaryDirectory() as tempdir:
            db_path = Path(tempdir) / "demo.db"
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                exit_code = main(
                    [
                        "--db",
                        str(db_path),
                        "--json",
                        "--rate",
                        "1000",
                        "--concurrency",
                        "4",
                        "--browser-startup",
                        "0",
                        "--log-level",
                        "CRITICAL",
                        *extra_args,
                    ]
                )
            return exit_code, json.loads(output.getvalue())

    def test_demo_runs_and_reports_expected_counts(self) -> None:
        exit_code, summary = self._run_demo()

        self.assertEqual(exit_code, 0)
        self.assertEqual(summary["tasks"]["total"], 7)
        self.assertEqual(summary["tasks"]["succeeded"], 6)
        self.assertEqual(summary["tasks"]["failed"], 1)

        items = {item["target"]: item for item in summary["tasks"]["items"]}
        failed = [item for item in items.values() if item["status"] == "failed"]
        self.assertEqual([item["target"] for item in failed], ["u_bad"])
        self.assertIn("ValidationError", failed[0]["error"])
        self.assertEqual(items["u1004"]["engine"], "browser")
        self.assertEqual(items["u1006"]["engine"], "browser")
        self.assertEqual(items["u1001"]["engine"], "http")
        self.assertEqual(items["u_bad"]["engine"], "http")

        self.assertEqual(summary["storage"]["raw"], 7)
        self.assertEqual(summary["storage"]["clean"], 6)

        counters = summary["metrics"]["counters"]
        self.assertEqual(counters["tasks.succeeded"], 6)
        self.assertEqual(counters["tasks.failed"], 1)
        self.assertGreaterEqual(counters["fetch.retries"], 2)
        self.assertEqual(counters["engine.http.requests"], 7)
        self.assertEqual(counters["engine.http.success"], 5)
        self.assertEqual(counters["engine.http.challenge"], 2)
        self.assertEqual(counters.get("engine.http.browser_required", 0), 0)
        self.assertEqual(counters["engine.fallback.used"], 2)
        self.assertEqual(counters["engine.browser.success"], 2)
        self.assertEqual(counters.get("engine.browser.error", 0), 0)

    def test_canvas_user_requires_html_shell_trigger(self) -> None:
        exit_code, summary = self._run_demo("--with-canvas")

        self.assertEqual(exit_code, 0)
        self.assertEqual(summary["tasks"]["total"], 8)
        self.assertEqual(summary["tasks"]["succeeded"], 6)
        self.assertEqual(summary["tasks"]["failed"], 2)
        items = {item["target"]: item for item in summary["tasks"]["items"]}
        self.assertEqual(items["u1007"]["status"], "failed")
        self.assertIn("EngineUnavailable", items["u1007"]["error"])
        self.assertEqual(summary["storage"]["raw"], 7)
        self.assertEqual(summary["storage"]["clean"], 6)
        counters = summary["metrics"]["counters"]
        self.assertEqual(counters["engine.http.requests"], 8)
        self.assertEqual(counters["engine.http.browser_required"], 1)
        self.assertEqual(counters["engine.fallback.used"], 3)
        self.assertEqual(counters["engine.browser.requests"], 3)
        self.assertEqual(counters["engine.browser.success"], 2)
        self.assertEqual(counters["engine.browser.error"], 1)

    def test_canvas_data_endpoint_requires_render_headers(self) -> None:
        server, thread, base_url = start_server(SECRET)
        try:
            transport = UrllibTransport()
            url = f"{base_url}/webgui/profile?user_id=u1007"
            rejected = transport.request("GET", url)
            accepted = transport.request(
                "GET",
                url,
                headers={
                    "X-Render-Mode": "canvas",
                    "X-Canvas-Checksum": "12345",
                },
            )
        finally:
            stop_server(server, thread)
        self.assertEqual(rejected.status, 403)
        self.assertEqual(rejected.json()["error"], "render_required")
        self.assertEqual(accepted.status, 200)
        payload = accepted.json()
        self.assertEqual(payload["user_id"], "u1007")
        self.assertEqual(payload["rendered_with"], "canvas")

    def test_unsigned_request_is_rejected(self) -> None:
        server, thread, base_url = start_server(SECRET)
        try:
            response = UrllibTransport().request(
                "GET", f"{base_url}/api/profile?user_id=u1001"
            )
        finally:
            stop_server(server, thread)
        self.assertEqual(response.status, 400)
        self.assertEqual(response.json()["error"], "missing_auth_parameters")

    def test_tampered_signature_is_rejected(self) -> None:
        server, thread, base_url = start_server(SECRET)
        try:
            response = UrllibTransport().request(
                "GET",
                f"{base_url}/api/profile?user_id=u1001&ts=1700000000&sig=deadbeef",
            )
        finally:
            stop_server(server, thread)
        self.assertEqual(response.status, 401)
        self.assertEqual(response.json()["error"], "invalid_signature")

    def test_signed_plain_request_is_challenged_for_protected_user(self) -> None:
        server, thread, base_url = start_server(SECRET)
        try:
            signer = MockSigner(SECRET)
            url = f"{base_url}/api/profile?user_id=u1004"
            signed = with_query_params(url, signer.sign(url))
            response = UrllibTransport().request("GET", signed)
        finally:
            stop_server(server, thread)
        self.assertEqual(response.status, 403)
        self.assertEqual(response.json()["error"], "challenge_required")

    def test_health_endpoint(self) -> None:
        server, thread, base_url = start_server(SECRET)
        try:
            response = UrllibTransport().request("GET", f"{base_url}/health")
        finally:
            stop_server(server, thread)
        self.assertEqual(response.status, 200)
        self.assertTrue(response.json()["ok"])


if __name__ == "__main__":
    unittest.main()
