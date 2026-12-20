"""Fast-path engine: signed HTTP request through the fetch pipeline."""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

from collector.core.errors import (
    BrowserRequired,
    ChallengeRequired,
    EngineError,
    FetchError,
)
from collector.core.models import Identity
from collector.engines.base import EngineResult
from collector.fetch.client import FetchClient
from collector.fetch.transport import Response

CHALLENGE_ERRORS = frozenset({"challenge_required", "challenge"})


class HttpEngine:
    """Cheap, high-throughput path.

    It reuses ``FetchClient`` (signing, rate limiting, retries) and emits an
    explicit escalation error only for two kinds of positive browser signals:

    * a 403 with a challenge marker -> ``ChallengeRequired``;
    * a 2xx HTML/render shell -> ``BrowserRequired``.

    Other failures keep their original type: a signing bug, a broken JSON
    contract, or exhausted retries must not silently burn browser capacity.
    """

    name = "http"

    def __init__(self, client: FetchClient) -> None:
        self._client = client

    def fetch(
        self, url: str, *, identity: Identity | None = None
    ) -> EngineResult:
        started = time.perf_counter()
        response = self._client.get(
            url, identity=identity, allow_statuses=(403,)
        )

        marker = _challenge_marker(response)
        if marker is not None:
            raise ChallengeRequired(
                f"fast engine received {marker!r} for {url}",
                status=response.status,
            )

        if response.status >= 400:
            raise FetchError(
                f"HTTP {response.status}: {response.body[:200]!r}",
                status=response.status,
            )

        if _is_html_shell(response):
            raise BrowserRequired(
                f"fast engine received an HTML render shell for {url}",
                status=response.status,
            )

        try:
            payload: Any = response.json()
        except (UnicodeDecodeError, ValueError) as exc:
            raise EngineError(f"fast engine received invalid JSON: {exc}") from exc

        return EngineResult(
            engine=self.name,
            status=response.status,
            url=response.url,
            payload=payload,
            elapsed=time.perf_counter() - started,
        )


def _header(headers: Mapping[str, str], name: str) -> str:
    wanted = name.lower()
    for key, value in headers.items():
        if key.lower() == wanted:
            return value
    return ""


def _is_html_shell(response: Response) -> bool:
    """Recognize an HTML page without treating arbitrary bad JSON as one.

    Explicit HTML content types are authoritative. If the server omitted or
    generalized the content type, an HTML document prefix is accepted too; a
    response labelled JSON stays on the JSON contract path.
    """

    content_type = _header(response.headers, "Content-Type").lower()
    if "text/html" in content_type or "application/xhtml+xml" in content_type:
        return True
    if "json" in content_type:
        return False
    prefix = response.body.lstrip()[:256].lower()
    return prefix.startswith((b"<!doctype html", b"<html"))


def _challenge_marker(response: Response) -> str | None:
    if response.status != 403:
        return None
    try:
        body = response.json()
    except (UnicodeDecodeError, ValueError):
        return None
    if not isinstance(body, dict):
        return None
    error = body.get("error")
    if isinstance(error, str) and error in CHALLENGE_ERRORS:
        return error
    return None
