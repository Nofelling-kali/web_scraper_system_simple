"""HTTP transport contract and a standard-library implementation."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Protocol

from collector.core.errors import FetchError


@dataclass(frozen=True)
class Response:
    """A transport-independent HTTP response."""

    status: int
    headers: Mapping[str, str]
    body: bytes
    url: str
    elapsed: float

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))


class Transport(Protocol):
    """Send a request and return a response, including 4xx/5xx statuses."""

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        timeout: float = 5.0,
    ) -> Response:
        ...


class UrllibTransport:
    """A dependency-free transport that ignores environment proxies.

    Ignoring environment proxies is deliberate: the public demo must never
    accidentally send traffic through a developer's local proxy or to a
    non-local host.
    """

    def __init__(self) -> None:
        self._opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({})
        )

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: Mapping[str, str] | None = None,
        timeout: float = 5.0,
    ) -> Response:
        request = urllib.request.Request(
            url,
            method=method,
            headers=dict(headers or {}),
        )
        started = time.perf_counter()
        try:
            with self._opener.open(request, timeout=timeout) as response:
                body = response.read()
                return Response(
                    status=int(response.status),
                    headers=dict(response.headers.items()),
                    body=body,
                    url=response.geturl(),
                    elapsed=time.perf_counter() - started,
                )
        except urllib.error.HTTPError as exc:
            body = exc.read()
            return Response(
                status=int(exc.code),
                headers=dict(exc.headers.items()) if exc.headers else {},
                body=body,
                url=url,
                elapsed=time.perf_counter() - started,
            )
        except urllib.error.URLError as exc:
            raise FetchError(f"request failed: {exc.reason}") from exc
        except TimeoutError as exc:
            raise FetchError("request timed out") from exc
