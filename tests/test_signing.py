"""The demo signer is deterministic, tamper-evident, and time-bounded."""

from __future__ import annotations

import unittest

from collector.core.models import Identity
from collector.signing.mock import MockSigner, verify_mock_signature

SECRET = "unit-test-secret"
NOW = 1_700_000_000.0
IDENTITY = Identity(
    identity_id="identity-1",
    account_id="account-1",
    fingerprint_id="fingerprint-1",
)


class MockSignerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.signer = MockSigner(SECRET, clock=lambda: NOW)

    def test_signature_is_deterministic(self) -> None:
        first = self.signer.sign("http://example.com/p?user_id=u1", identity=IDENTITY)
        second = self.signer.sign("http://example.com/p?user_id=u1", identity=IDENTITY)
        self.assertEqual(first, second)
        self.assertEqual(first["ts"], "1700000000")
        self.assertEqual(len(first["sig"]), 32)
        self.assertEqual(first["identity"], "identity-1")

    def test_query_order_does_not_change_signature(self) -> None:
        first = self.signer.sign("http://example.com/p?a=1&b=2", identity=IDENTITY)
        second = self.signer.sign("http://example.com/p?b=2&a=1", identity=IDENTITY)
        self.assertEqual(first["sig"], second["sig"])

    def test_verification_accepts_fresh_signature(self) -> None:
        url = "http://example.com/p?user_id=u1"
        params = self.signer.sign(url, identity=IDENTITY)
        self.assertTrue(
            verify_mock_signature(
                SECRET,
                url,
                timestamp=params["ts"],
                signature=params["sig"],
                identity_id=params["identity"],
                now=NOW,
            )
        )

    def test_verification_rejects_tampered_url(self) -> None:
        url = "http://example.com/p?user_id=u1"
        params = self.signer.sign(url, identity=IDENTITY)
        self.assertFalse(
            verify_mock_signature(
                SECRET,
                "http://example.com/p?user_id=u2",
                timestamp=params["ts"],
                signature=params["sig"],
                identity_id=params["identity"],
                now=NOW,
            )
        )

    def test_verification_rejects_expired_timestamp(self) -> None:
        url = "http://example.com/p?user_id=u1"
        params = self.signer.sign(url, identity=IDENTITY)
        self.assertFalse(
            verify_mock_signature(
                SECRET,
                url,
                timestamp=params["ts"],
                signature=params["sig"],
                identity_id=params["identity"],
                now=NOW + 301,
            )
        )

    def test_verification_rejects_identity_swap(self) -> None:
        url = "http://example.com/p?user_id=u1"
        params = self.signer.sign(url, identity=IDENTITY)
        self.assertFalse(
            verify_mock_signature(
                SECRET,
                url,
                timestamp=params["ts"],
                signature=params["sig"],
                identity_id="identity-2",
                now=NOW,
            )
        )

    def test_empty_secret_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            MockSigner("")


if __name__ == "__main__":
    unittest.main()
