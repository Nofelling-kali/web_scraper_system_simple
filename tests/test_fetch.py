"""Fetch pipeline: retries, status handling, and rate limiting."""

from __future__ import annotations

import unittest

from collector.core.errors import FetchError, RetryableFetchError
from collector.fetch.client import FetchClient
from collector.fetch.limiter import TokenBucket
from collector.fetch.retry import retry_call
from collector.fetch.transport import Response
from collector.signing.mock import MockSigner


def make_response(status: int, *, headers: dict[str, str] | None = None) -> Response:
    return Response(
        status=status,
        headers=headers or {},
        body=b"{}",
        url="http://example.com/p",
        elapsed=0.0,
    )


class FakeTransport:
    def __init__(self, outcomes: list[object]) -> None:
        self.outcomes = list(outcomes)
        self.calls: list[str] = []

    def request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        timeout: float = 5.0,
    ) -> Response:
        self.calls.append(url)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        assert isinstance(outcome, Response)
        return outcome


def make_client(transport: FakeTransport, *, retries: int = 3) -> FetchClient:
    return FetchClient(
        transport,  # type: ignore[arg-type]
        MockSigner("secret"),
        TokenBucket(10_000),
        max_retries=retries,
        retry_base_delay=0.0,
        retry_max_delay=0.0,
        timeout=1.0,
    )


class FetchClientTests(unittest.TestCase):
    def test_retries_transient_status_then_succeeds(self) -> None:
        transport = FakeTransport([make_response(503), make_response(200)])
        client = make_client(transport)
        response = client.get("http://example.com/p?user_id=u1")
        self.assertEqual(response.status, 200)
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(client.metrics.snapshot()["counters"]["fetch.retries"], 1)

    def test_client_error_is_not_retried(self) -> None:
        transport = FakeTransport([make_response(400)])
        client = make_client(transport)
        with self.assertRaises(FetchError):
            client.get("http://example.com/p?user_id=u1")
        self.assertEqual(len(transport.calls), 1)

    def test_connection_error_is_retried(self) -> None:
        transport = FakeTransport([FetchError("connection refused"), make_response(200)])
        client = make_client(transport)
        response = client.get("http://example.com/p?user_id=u1")
        self.assertEqual(response.status, 200)
        self.assertEqual(len(transport.calls), 2)

    def test_exhausted_retries_surface_as_retryable_error(self) -> None:
        transport = FakeTransport(
            [make_response(503), make_response(503), make_response(503)]
        )
        client = make_client(transport)
        with self.assertRaises(RetryableFetchError):
            client.get("http://example.com/p?user_id=u1")
        self.assertEqual(len(transport.calls), 3)

    def test_retry_after_header_is_honored(self) -> None:
        transport = FakeTransport(
            [make_response(429, headers={"Retry-After": "0"}), make_response(200)]
        )
        client = make_client(transport)
        response = client.get("http://example.com/p?user_id=u1")
        self.assertEqual(response.status, 200)
        self.assertEqual(len(transport.calls), 2)

    def test_allowed_error_status_is_returned_for_inspection(self) -> None:
        transport = FakeTransport([make_response(403)])
        client = make_client(transport)
        response = client.get(
            "http://example.com/p?user_id=u1", allow_statuses=(403,)
        )
        self.assertEqual(response.status, 403)

    def test_signed_url_contains_auth_parameters(self) -> None:
        transport = FakeTransport([make_response(200)])
        client = make_client(transport)
        client.get("http://example.com/p?user_id=u1")
        self.assertIn("sig=", transport.calls[0])
        self.assertIn("ts=", transport.calls[0])


class RetryCallTests(unittest.TestCase):
    def test_backoff_is_exponential_without_jitter(self) -> None:
        delays: list[float] = []
        attempts = {"count": 0}

        def flaky() -> str:
            attempts["count"] += 1
            if attempts["count"] < 3:
                raise RetryableFetchError("temporary")
            return "ok"

        result = retry_call(
            flaky,
            attempts=3,
            base_delay=0.1,
            jitter=0.0,
            sleep=delays.append,
        )
        self.assertEqual(result, "ok")
        self.assertEqual(len(delays), 2)
        self.assertAlmostEqual(delays[0], 0.1)
        self.assertAlmostEqual(delays[1], 0.2)

    def test_non_retryable_error_propagates_immediately(self) -> None:
        calls = {"count": 0}

        def failing() -> str:
            calls["count"] += 1
            raise FetchError("permanent")

        with self.assertRaises(FetchError):
            retry_call(failing, attempts=3, sleep=lambda _: None)
        self.assertEqual(calls["count"], 1)


class TokenBucketTests(unittest.TestCase):
    def test_rejects_invalid_rate(self) -> None:
        with self.assertRaises(ValueError):
            TokenBucket(0)

    def test_rejects_oversized_acquire(self) -> None:
        bucket = TokenBucket(10, capacity=2)
        with self.assertRaises(ValueError):
            bucket.acquire(3)

    def test_acquire_waits_when_empty(self) -> None:
        bucket = TokenBucket(100, capacity=1)
        bucket.acquire(1)
        waited = bucket.acquire(1)
        self.assertGreater(waited, 0.003)


if __name__ == "__main__":
    unittest.main()
