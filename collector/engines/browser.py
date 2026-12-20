"""Fallback engine contracts and the local simulated browser backend.

No anti-detect patch, browser profile, or vendor SDK is shipped here. The
``BrowserBackend`` protocol is the extension point implemented by two
public backends:

* ``SimulatedBrowserBackend`` (this module) reproduces the mock site's
  challenge-token flow with plain HTTP so the router, metrics, and fallback
  semantics work with zero dependencies. It does not execute JavaScript or
  render Canvas.
* ``PlaywrightChromiumBackend`` (optional ``[browser]`` extra) launches a real
  Chromium page through Playwright for browser-rendered pages.
"""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from typing import Protocol
from urllib.parse import parse_qsl, quote, urlsplit

from collector.core.errors import EngineUnavailable, FetchError
from collector.core.models import Identity
from collector.core.urls import with_query_params
from collector.engines.base import EngineResult
from collector.fetch.transport import Response, Transport, UrllibTransport
from collector.signing.base import Signer


class BrowserBackend(Protocol):
    """Adapter boundary for a real browser driver."""

    def fetch_json(
        self, url: str, *, identity: Identity | None = None
    ) -> Response:
        ...


class BrowserEngine:
    """Wrap a browser backend and normalize its output into ``EngineResult``."""

    name = "browser"

    def __init__(self, backend: BrowserBackend) -> None:
        self._backend = backend

    def fetch(
        self, url: str, *, identity: Identity | None = None
    ) -> EngineResult:
        started = time.perf_counter()
        try:
            response = self._backend.fetch_json(url, identity=identity)
        except FetchError as exc:
            raise EngineUnavailable(f"browser backend failed: {exc}") from exc
        except EngineUnavailable:
            raise

        if response.status >= 400:
            raise EngineUnavailable(
                f"browser backend returned HTTP {response.status}"
            )
        try:
            payload = response.json()
        except (UnicodeDecodeError, ValueError) as exc:
            raise EngineUnavailable(
                f"browser backend returned invalid JSON: {exc}"
            ) from exc

        return EngineResult(
            engine=self.name,
            status=response.status,
            url=response.url,
            payload=payload,
            elapsed=time.perf_counter() - started,
        )


def _bootstrap_browser_token(
    transport: Transport,
    url: str,
    *,
    timeout: float,
) -> str:
    """Perform the mock site's browser-session bootstrap and return a token."""

    parts = urlsplit(url)
    origin = f"{parts.scheme}://{parts.netloc}"
    user_id = dict(parse_qsl(parts.query, keep_blank_values=True)).get(
        "user_id", ""
    )

    page = transport.request(
        "GET",
        f"{origin}/browser/session?user_id={quote(user_id, safe='')}",
        timeout=timeout,
    )
    if page.status != 200:
        raise FetchError(
            f"browser session bootstrap returned HTTP {page.status}"
        )
    try:
        bootstrap = page.json()
    except (UnicodeDecodeError, ValueError) as exc:
        raise FetchError(
            "browser session bootstrap returned invalid JSON"
        ) from exc
    if not isinstance(bootstrap, dict) or not {"challenge", "nonce"}.issubset(
        bootstrap
    ):
        raise FetchError("browser session bootstrap response is malformed")

    return hashlib.sha256(
        f"{bootstrap['challenge']}:{bootstrap['nonce']}:{user_id}".encode(
            "utf-8"
        )
    ).hexdigest()


def _signed_browser_request(
    url: str,
    signer: Signer,
    identity: Identity | None,
    token: str,
) -> tuple[str, dict[str, str]]:
    """Build the signed URL and browser-session headers for a mock site."""

    signed_url = with_query_params(url, signer.sign(url, identity=identity))
    headers = {
        "X-Engine": "browser",
        "X-Browser-Token": token,
    }
    return signed_url, headers


class SimulatedBrowserBackend:
    """Local stand-in for a browser driver.

    A real browser opens a page, runs the site's JavaScript, and lets the page
    sign and send its own request. The simulator reproduces the mock site's
    challenge-token flow without executing any JavaScript:

    1. simulate browser/context startup (configurable ``startup_delay``);
    2. load ``/browser/session`` to obtain a challenge and nonce;
    3. "execute" the page logic to derive a browser token;
    4. send the signed request with browser session headers.

    It deliberately cannot render the ``u1007`` Canvas page: that page returns
    HTML even after the token step, so the simulator fails with a clear
    invalid-JSON error. Use ``PlaywrightChromiumBackend`` for that scenario.

    ``startup_delay`` is a **simulated** cost, not a measurement of Chromium.
    """

    def __init__(
        self,
        signer: Signer,
        *,
        transport: Transport | None = None,
        startup_delay: float = 0.05,
        sleep: Callable[[float], None] = time.sleep,
        timeout: float = 5.0,
    ) -> None:
        if startup_delay < 0:
            raise ValueError("startup_delay must be >= 0")
        self._signer = signer
        self._transport = transport or UrllibTransport()
        self._startup_delay = startup_delay
        self._sleep = sleep
        self._timeout = timeout

    def fetch_json(
        self, url: str, *, identity: Identity | None = None
    ) -> Response:
        if self._startup_delay:
            self._sleep(self._startup_delay)

        token = _bootstrap_browser_token(
            self._transport, url, timeout=self._timeout
        )
        signed_url, headers = _signed_browser_request(
            url, self._signer, identity, token
        )
        return self._transport.request(
            "GET",
            signed_url,
            headers=headers,
            timeout=self._timeout,
        )
