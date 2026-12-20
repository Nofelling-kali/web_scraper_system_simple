"""The request pipeline: sign → rate-limit → transport → retry."""

from __future__ import annotations

import time
from collections.abc import Collection, Mapping

from collector.core.errors import FetchError, RetryableFetchError
from collector.core.models import Identity
from collector.core.urls import with_query_params
from collector.fetch.limiter import TokenBucket
from collector.fetch.retry import retry_call
from collector.fetch.transport import Response, Transport
from collector.observability.metrics import Metrics
from collector.signing.base import Signer


class FetchClient:
    """A small, composable HTTP client.

    Responsibilities:
      * ask the signer for authentication parameters;
      * append them to the URL;
      * acquire a rate-limit token;
      * send the request through a pluggable transport;
      * retry transient failures with exponential backoff.
    """

    def __init__(
        self,
        transport: Transport,
        signer: Signer,
        limiter: TokenBucket,
        *,
        max_retries: int = 3,
        timeout: float = 5.0,
        retry_base_delay: float = 0.05,
        retry_max_delay: float = 0.5,
        metrics: Metrics | None = None,
    ) -> None:
        self._transport = transport
        self._signer = signer
        self._limiter = limiter
        self._max_retries = max_retries
        self._timeout = timeout
        self._retry_base_delay = retry_base_delay
        self._retry_max_delay = retry_max_delay
        self._metrics = metrics or Metrics()

    @property
    def metrics(self) -> Metrics:
        return self._metrics

    def get(
        self,
        url: str,
        *,
        identity: Identity | None = None,
        headers: Mapping[str, str] | None = None,
        allow_statuses: Collection[int] = (),
    ) -> Response:
        def attempt() -> Response:
            signed = self._signer.sign(url, identity=identity)
            final_url = with_query_params(url, signed)

            self._limiter.acquire()
            started = time.perf_counter()
            try:
                response = self._transport.request(
                    "GET",
                    final_url,
                    headers=headers,
                    timeout=self._timeout,
                )
            except FetchError as exc:
                # Transport errors are connection/timeout failures: retryable.
                raise RetryableFetchError(str(exc)) from exc
            finally:
                self._metrics.observe(
                    "fetch.latency", time.perf_counter() - started
                )

            self._metrics.incr("fetch.requests")

            if response.status == 429 or 500 <= response.status < 600:
                self._metrics.incr("fetch.retryable")
                raise RetryableFetchError(
                    f"retryable HTTP status {response.status}",
                    status=response.status,
                    retry_after=_retry_after_seconds(response),
                )

            if response.status in allow_statuses:
                # Callers that need to inspect a specific 4xx (for example the
                # fast engine classifying a 403 challenge) opt in explicitly.
                return response

            if response.status >= 400:
                self._metrics.incr("fetch.failures")
                raise FetchError(
                    f"HTTP {response.status}: {response.body[:200]!r}",
                    status=response.status,
                )

            return response

        try:
            return retry_call(
                attempt,
                attempts=self._max_retries,
                base_delay=self._retry_base_delay,
                max_delay=self._retry_max_delay,
                on_retry=lambda attempt_no, error, delay: self._metrics.incr(
                    "fetch.retries"
                ),
            )
        except RetryableFetchError:
            self._metrics.incr("fetch.failures")
            raise


def _retry_after_seconds(response: Response) -> float | None:
    raw = response.headers.get("Retry-After") or response.headers.get(
        "retry-after"
    )
    if raw is None:
        return None
    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        return None
