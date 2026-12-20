"""Optional real-Chromium browser backend powered by Playwright.

Install the optional extra and a browser separately::

    pip install -e ".[browser]"
    python -m playwright install chromium

or pass ``channel="chrome"`` / ``channel="msedge"`` to reuse an installed
browser. Playwright is imported lazily, so the default zero-dependency
installation never imports it.

For each fetch this backend starts a fresh headless Chromium, opens the page
with the same mock browser-session headers as ``SimulatedBrowserBackend``, and:

* for a JSON response, returns the network response body directly;
* for an HTML page, waits for the page-defined readiness hook
  (``window.__ATLAS_READY__ === true``), reads the page-produced result
  (``window.__ATLAS_RESULT__``), and returns it as JSON.

The hooks are configurable for other page adapters. Starting a browser per
call is intentionally simple, thread-safe, and leak-free for a demo; a
production deployment would keep a context pool or dedicated browser worker.
No stealth patches, fingerprint spoofing, CAPTCHA solving, or vendor scripts
are included.
"""

from __future__ import annotations

import contextlib
import json
import time
from collections.abc import Mapping
from typing import Any

from collector.core.errors import EngineUnavailable, FetchError
from collector.core.models import Identity
from collector.engines.browser import (
    _bootstrap_browser_token,
    _signed_browser_request,
)
from collector.fetch.transport import Response, Transport, UrllibTransport
from collector.signing.base import Signer

DEFAULT_READY_EXPRESSION = "window.__ATLAS_READY__ === true"
DEFAULT_RESULT_EXPRESSION = "window.__ATLAS_RESULT__"


class PlaywrightChromiumBackend:
    """Execute browser-only pages in a real Chromium page."""

    def __init__(
        self,
        signer: Signer,
        *,
        transport: Transport | None = None,
        headless: bool = True,
        channel: str | None = None,
        executable_path: str | None = None,
        timeout: float = 20.0,
        ready_expression: str = DEFAULT_READY_EXPRESSION,
        result_expression: str = DEFAULT_RESULT_EXPRESSION,
    ) -> None:
        if timeout <= 0:
            raise ValueError("timeout must be > 0")
        if channel and executable_path:
            raise ValueError("specify either channel or executable_path, not both")
        if not ready_expression.strip():
            raise ValueError("ready_expression must not be empty")
        if not result_expression.strip():
            raise ValueError("result_expression must not be empty")
        self._signer = signer
        self._transport = transport or UrllibTransport()
        self._headless = headless
        self._channel = channel
        self._executable_path = executable_path
        self._timeout = timeout
        self._ready_expression = ready_expression
        self._result_expression = result_expression

    def fetch_json(
        self, url: str, *, identity: Identity | None = None
    ) -> Response:
        started = time.perf_counter()
        token = _bootstrap_browser_token(
            self._transport, url, timeout=self._timeout
        )
        signed_url, headers = _signed_browser_request(
            url, self._signer, identity, token
        )
        sync_playwright, PlaywrightError, PlaywrightTimeoutError = (
            _load_playwright()
        )

        launch_kwargs: dict[str, Any] = {"headless": self._headless}
        if self._channel:
            launch_kwargs["channel"] = self._channel
        if self._executable_path:
            launch_kwargs["executable_path"] = self._executable_path
        timeout_ms = self._timeout * 1000

        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch(**launch_kwargs)
                try:
                    context = browser.new_context(
                        extra_http_headers=headers
                    )
                    page = context.new_page()
                    response = page.goto(
                        signed_url,
                        wait_until="domcontentloaded",
                        timeout=timeout_ms,
                    )
                    if response is None:
                        raise FetchError(
                            "browser navigation returned no response"
                        )
                    status = response.status
                    response_headers = dict(response.headers)
                    if status < 400 and _is_html_response(response_headers):
                        page.wait_for_function(
                            self._ready_expression, timeout=timeout_ms
                        )
                        payload = page.evaluate(self._result_expression)
                        if payload is None:
                            raise FetchError(
                                "browser page became ready but produced no "
                                "result"
                            )
                        body = json.dumps(payload, ensure_ascii=False).encode(
                            "utf-8"
                        )
                        return Response(
                            status=status,
                            headers={
                                "Content-Type": (
                                    "application/json; charset=utf-8"
                                )
                            },
                            body=body,
                            url=page.url,
                            elapsed=time.perf_counter() - started,
                        )

                    return Response(
                        status=status,
                        headers=response_headers,
                        body=response.body(),
                        url=response.url,
                        elapsed=time.perf_counter() - started,
                    )
                finally:
                    with contextlib.suppress(Exception):
                        browser.close()
        except PlaywrightTimeoutError as exc:
            raise FetchError(
                f"browser page timed out after {self._timeout:g}s: "
                f"{_brief(exc)}"
            ) from exc
        except PlaywrightError as exc:
            raise FetchError(
                f"Chromium/Playwright failed: {_brief(exc)}"
            ) from exc


def _load_playwright() -> tuple[Any, type[Exception], type[Exception]]:
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise EngineUnavailable(
            "Playwright is not installed; run "
            "'pip install -e \".[browser]\"' and "
            "'python -m playwright install chromium'"
        ) from exc
    return sync_playwright, PlaywrightError, PlaywrightTimeoutError


def _header(headers: Mapping[str, str], name: str) -> str:
    wanted = name.lower()
    for key, value in headers.items():
        if key.lower() == wanted:
            return value
    return ""


def _is_html_response(headers: Mapping[str, str]) -> bool:
    content_type = _header(headers, "Content-Type").lower()
    return "text/html" in content_type or "application/xhtml+xml" in content_type


def _brief(exc: BaseException) -> str:
    text = " ".join(str(exc).split())
    return text[:300]
