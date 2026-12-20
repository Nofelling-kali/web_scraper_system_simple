"""A local mock site used by the demo and tests.

The server is deliberately simple: a signed JSON endpoint, one flaky user to
exercise retries, protected users that require a browser session token, one
HTML/Canvas WebGUI page (`u1007`) whose data only appears after the page draws
to a Canvas and fetches its profile, and one malformed user to exercise
governance. It never contacts the public internet.
"""

from __future__ import annotations

import hashlib
import json
import logging
import secrets
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlparse

from collector.signing.mock import verify_mock_signature

logger = logging.getLogger(__name__)

PROFILES = {
    "u1001": {
        "user_id": "u1001",
        "nickname": "Alice",
        "bio": "Data engineer who likes clean pipelines.",
        "followers": 1200,
    },
    "u1002": {
        "user_id": "u1002",
        "nickname": "Bob",
        "bio": "Reliability is a feature.",
        "followers": 340,
    },
    "u1003": {
        "user_id": "u1003",
        "nickname": "Carol",
        "bio": "Storage, metrics, and long walks.",
        "followers": 5600,
    },
    "u1004": {
        "user_id": "u1004",
        "nickname": "Dave",
        "bio": "I break things on purpose.",
        "followers": 42,
    },
    "u1005": {
        "user_id": "u1005",
        "nickname": "Eve",
        "bio": "Security reviews and coffee.",
        "followers": 780,
    },
    "u1006": {
        "user_id": "u1006",
        "nickname": "Frank",
        "bio": "Synthetic data is still data.",
        "followers": 9001,
    },
    "u1007": {
        "user_id": "u1007",
        "nickname": "Grace",
        "bio": "Renders dashboards on canvas and nowhere else.",
        "followers": 2048,
    },
}

# These users model a site that answers unsigned/plain HTTP clients with a
# challenge. Only the browser flow (session bootstrap + token) can read them.
PROTECTED_USERS = frozenset({"u1004", "u1006"})

# This user models a WebGUI page: the fast path receives an HTML shell whose
# JavaScript draws a Canvas, derives a checksum from its pixels, then fetches
# the profile JSON. A plain HTTP client never executes that page logic.
CANVAS_USER = "u1007"

CANVAS_PAGE_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Atlas Canvas Profile</title>
</head>
<body>
  <h1>Atlas Canvas Profile</h1>
  <canvas id="profile-canvas" width="240" height="80"></canvas>
  <p id="status">rendering...</p>
  <script>
    window.__ATLAS_READY__ = false;
    (function () {
      var canvas = document.getElementById("profile-canvas");
      var ctx = canvas.getContext("2d");
      if (!ctx) {
        window.__ATLAS_ERROR__ = "canvas 2d context unavailable";
        return;
      }
      ctx.fillStyle = "#0f172a";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      for (var i = 0; i < 12; i += 1) {
        ctx.fillStyle = "hsl(" + ((i * 29) % 360) + " 70% 55%)";
        ctx.fillRect(12 + i * 18, 18 + (i % 3) * 8, 12, 34);
      }
      var pixels = ctx.getImageData(0, 0, canvas.width, canvas.height).data;
      var checksum = 0;
      for (var p = 0; p < pixels.length; p += 4) {
        checksum = (checksum * 31 + pixels[p] + pixels[p + 1] * 3
          + pixels[p + 2] * 7) >>> 0;
      }
      var userId = new URLSearchParams(window.location.search).get("user_id")
        || "u1007";
      fetch("/webgui/profile?user_id=" + encodeURIComponent(userId), {
        headers: {
          "X-Render-Mode": "canvas",
          "X-Canvas-Checksum": String(checksum)
        }
      })
        .then(function (response) {
          if (!response.ok) {
            throw new Error("profile request failed: HTTP " + response.status);
          }
          return response.json();
        })
        .then(function (payload) {
          document.getElementById("status").textContent =
            "rendered profile: " + payload.nickname;
          window.__ATLAS_RESULT__ = payload;
          window.__ATLAS_CANVAS__ = {
            checksum: checksum,
            preview: canvas.toDataURL("image/png").slice(0, 40)
          };
          window.__ATLAS_READY__ = true;
        })
        .catch(function (error) {
          window.__ATLAS_ERROR__ = String(error);
        });
    })();
  </script>
</body>
</html>
"""

_FAIL_LOCK = threading.Lock()
_FAIL_COUNTS: dict[str, int] = {}
_BROWSER_LOCK = threading.Lock()
_BROWSER_TOKENS: dict[str, str] = {}


class MockHTTPServer(ThreadingHTTPServer):
    """Thread-per-connection server with a listen backlog sized for benchmarks.

    The stdlib default backlog is 5, which causes SYN retransmits (and
    multi-hundred-millisecond outliers) when a benchmark opens more than a
    handful of simultaneous connections.
    """

    daemon_threads = True
    request_queue_size = 128


def reset_state() -> None:
    """Reset per-run server state (used by tests and the demo)."""

    with _FAIL_LOCK:
        _FAIL_COUNTS.clear()
    with _BROWSER_LOCK:
        _BROWSER_TOKENS.clear()


def _profile_for(user_id: str) -> dict[str, object]:
    if user_id in PROFILES:
        return dict(PROFILES[user_id])
    digest = hashlib.sha256(user_id.encode("utf-8")).hexdigest()
    return {
        "user_id": user_id,
        "nickname": f"user-{digest[:6]}",
        "bio": "Synthetic profile generated by the local mock site.",
        "followers": int(digest[:4], 16) % 10000,
    }


def make_handler(secret: str) -> type[BaseHTTPRequestHandler]:
    class MockHandler(BaseHTTPRequestHandler):
        server_version = "AtlasMock/1.0"
        protocol_version = "HTTP/1.1"
        # Headers and body are written separately; without TCP_NODELAY a
        # small second write can wait on Nagle/delayed-ACK and add tens of
        # milliseconds of fake latency to loopback benchmarks.
        disable_nagle_algorithm = True

        def do_GET(self) -> None:  # noqa: N802 - stdlib naming
            parsed = urlparse(self.path)
            if parsed.path == "/health":
                self._send_json(200, {"ok": True})
                return
            if parsed.path == "/browser/session":
                query = dict(parse_qsl(parsed.query, keep_blank_values=True))
                user_id = query.get("user_id", "")
                challenge = secrets.token_hex(16)
                nonce = secrets.token_hex(8)
                token = hashlib.sha256(
                    f"{challenge}:{nonce}:{user_id}".encode("utf-8")
                ).hexdigest()
                with _BROWSER_LOCK:
                    _BROWSER_TOKENS[token] = user_id
                self._send_json(
                    200, {"challenge": challenge, "nonce": nonce}
                )
                return
            if parsed.path == "/webgui/profile":
                query = dict(parse_qsl(parsed.query, keep_blank_values=True))
                user_id = query.get("user_id", "")
                if (
                    self.headers.get("X-Render-Mode", "").lower()
                    != "canvas"
                    or not self.headers.get("X-Canvas-Checksum", "").strip()
                ):
                    self._send_json(403, {"error": "render_required"})
                    return
                if user_id != CANVAS_USER:
                    self._send_json(404, {"error": "not_found"})
                    return
                profile = _profile_for(user_id)
                profile["rendered_with"] = "canvas"
                self._send_json(200, profile)
                return
            if parsed.path != "/api/profile":
                self._send_json(404, {"error": "not_found"})
                return

            query = dict(parse_qsl(parsed.query, keep_blank_values=True))
            user_id = query.get("user_id", "")
            timestamp = query.get("ts", "")
            signature = query.get("sig", "")
            identity_id = query.get("identity", "")

            if not user_id or not timestamp or not signature:
                self._send_json(400, {"error": "missing_auth_parameters"})
                return

            host = self.headers.get("Host", "")
            request_url = f"http://{host}{self.path}"
            if not verify_mock_signature(
                secret,
                request_url,
                timestamp=timestamp,
                signature=signature,
                identity_id=identity_id,
            ):
                self._send_json(401, {"error": "invalid_signature"})
                return

            # Protected users require a one-time browser session token.
            if user_id in PROTECTED_USERS and not self._accept_browser_token(
                user_id
            ):
                self._send_json(403, {"error": "challenge_required"})
                return

            # One deliberately flaky user: the first two attempts return 503.
            if user_id == "u1002":
                with _FAIL_LOCK:
                    count = _FAIL_COUNTS.get(user_id, 0)
                    _FAIL_COUNTS[user_id] = count + 1
                if count < 2:
                    self._send_json(
                        503,
                        {"error": "temporarily_unavailable"},
                        headers={"Retry-After": "0"},
                    )
                    return

            # One deliberately malformed record: governance should reject it.
            if user_id == "u_bad":
                self._send_json(
                    200,
                    {
                        "user_id": "u_bad",
                        "bio": "missing nickname and invalid followers",
                        "followers": "not-a-number",
                    },
                )
                return

            # WebGUI shell: the fast path sees HTML, only a browser renders it.
            if user_id == CANVAS_USER:
                self._send_html(200, CANVAS_PAGE_HTML)
                return

            self._send_json(200, _profile_for(user_id))

        def _accept_browser_token(self, user_id: str) -> bool:
            token = self.headers.get("X-Browser-Token", "")
            engine_header = self.headers.get("X-Engine", "")
            if not token or engine_header.lower() != "browser":
                return False
            with _BROWSER_LOCK:
                owner = _BROWSER_TOKENS.get(token)
                if owner != user_id:
                    return False
                del _BROWSER_TOKENS[token]
            return True

        def _send_json(
            self,
            status: int,
            payload: dict[str, object],
            *,
            headers: dict[str, str] | None = None,
        ) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, status: int, html: str) -> None:
            body = html.encode("utf-8")
            self.send_response(status)
            self.send_header(
                "Content-Type", "text/html; charset=utf-8"
            )
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args: object) -> None:
            logger.debug("mock-site: " + fmt, *args)

    return MockHandler


def start_server(
    secret: str,
    *,
    host: str = "127.0.0.1",
    port: int = 0,
) -> tuple[ThreadingHTTPServer, threading.Thread, str]:
    """Start the mock site on a background thread and return its base URL."""

    reset_state()
    server = MockHTTPServer((host, port), make_handler(secret))
    thread = threading.Thread(
        target=server.serve_forever,
        name="atlas-mock-site",
        daemon=True,
    )
    thread.start()
    base_url = f"http://{host}:{server.server_address[1]}"
    return server, thread, base_url


def stop_server(
    server: ThreadingHTTPServer, thread: threading.Thread
) -> None:
    server.shutdown()
    server.server_close()
    thread.join(timeout=2.0)
