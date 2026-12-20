"""Identity binding invariants and lease behavior."""

from __future__ import annotations

import unittest

from collector.core.errors import BindingConflict
from collector.core.models import Identity
from collector.identity.binding import BindingRegistry
from collector.identity.pool import IdentityPool


def identity(
    suffix: str,
    *,
    account: str | None = None,
    fingerprint: str | None = None,
    proxy: str | None = None,
) -> Identity:
    return Identity(
        identity_id=f"identity-{suffix}",
        account_id=account or f"account-{suffix}",
        fingerprint_id=fingerprint or f"fingerprint-{suffix}",
        proxy_url=proxy if proxy is not None else f"socks5://127.0.0.1:19{suffix}",
    )


class BindingRegistryTests(unittest.TestCase):
    def test_registers_and_looks_up(self) -> None:
        registry = BindingRegistry()
        item = identity("1")
        registry.register(item)
        self.assertEqual(registry.get("identity-1"), item)
        self.assertEqual(len(registry), 1)

    def test_rejects_duplicate_identity(self) -> None:
        registry = BindingRegistry()
        registry.register(identity("1"))
        with self.assertRaises(BindingConflict):
            registry.register(identity("1"))

    def test_rejects_shared_account(self) -> None:
        registry = BindingRegistry()
        registry.register(identity("1"))
        with self.assertRaises(BindingConflict):
            registry.register(identity("2", account="account-1"))

    def test_rejects_shared_fingerprint(self) -> None:
        registry = BindingRegistry()
        registry.register(identity("1"))
        with self.assertRaises(BindingConflict):
            registry.register(identity("2", fingerprint="fingerprint-1"))

    def test_rejects_shared_proxy(self) -> None:
        registry = BindingRegistry()
        registry.register(identity("1"))
        with self.assertRaises(BindingConflict):
            registry.register(identity("2", proxy="socks5://127.0.0.1:191"))

    def test_direct_connections_may_share_empty_proxy(self) -> None:
        registry = BindingRegistry()
        registry.register(identity("1", proxy=""))
        registry.register(identity("2", proxy=""))
        self.assertEqual(len(registry), 2)

    def test_unknown_identity_raises_key_error(self) -> None:
        with self.assertRaises(KeyError):
            BindingRegistry().get("missing")


class IdentityPoolTests(unittest.TestCase):
    def test_lease_returns_identity_to_pool(self) -> None:
        pool = IdentityPool([identity("1"), identity("2")])
        with pool.lease() as first:
            self.assertTrue(first.identity_id.startswith("identity-"))
        with pool.lease() as second:
            self.assertTrue(second.identity_id.startswith("identity-"))

    def test_empty_pool_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            IdentityPool([])

    def test_lease_times_out_when_exhausted(self) -> None:
        pool = IdentityPool([identity("1")])
        with pool.lease():
            with self.assertRaises(TimeoutError):
                with pool.lease(timeout=0.01):
                    pass


if __name__ == "__main__":
    unittest.main()
