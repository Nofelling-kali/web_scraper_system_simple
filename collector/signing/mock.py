"""A clearly-labelled demo signer.

This is **not** a real anti-bot algorithm. It exists so the public demo can
exercise the signing → request → verification path without shipping any
production SDK. The mock site verifies the same HMAC scheme.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from collections.abc import Callable, Mapping

from collector.core.models import Identity
from collector.core.urls import canonical_url

AUTH_PARAMS = ("ts", "sig", "identity")


def _payload(url: str, timestamp: str, identity_id: str) -> str:
    base = canonical_url(url, exclude=AUTH_PARAMS)
    return f"{base}|{timestamp}|{identity_id}"


def mock_signature(
    secret: str,
    url: str,
    timestamp: str,
    identity_id: str = "",
) -> str:
    """Return a truncated HMAC-SHA256 signature for the demo scheme."""

    digest = hmac.new(
        secret.encode("utf-8"),
        _payload(url, timestamp, identity_id).encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return digest[:32]


class MockSigner:
    """Demo signer with an injectable clock for deterministic tests."""

    def __init__(
        self,
        secret: str,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if not secret:
            raise ValueError("secret must not be empty")
        self._secret = secret
        self._clock = clock

    def sign(
        self, url: str, *, identity: Identity | None = None
    ) -> Mapping[str, str]:
        timestamp = str(int(self._clock()))
        identity_id = identity.identity_id if identity else ""
        params = {
            "ts": timestamp,
            "sig": mock_signature(self._secret, url, timestamp, identity_id),
        }
        if identity_id:
            params["identity"] = identity_id
        return params


def verify_mock_signature(
    secret: str,
    url: str,
    *,
    timestamp: str,
    signature: str,
    identity_id: str = "",
    now: float | None = None,
    window_seconds: int = 300,
) -> bool:
    """Verify a demo signature and enforce a timestamp freshness window."""

    try:
        timestamp_int = int(timestamp)
    except (TypeError, ValueError):
        return False

    current = time.time() if now is None else now
    if abs(current - timestamp_int) > window_seconds:
        return False

    expected = mock_signature(secret, url, timestamp, identity_id)
    return hmac.compare_digest(expected, signature)
