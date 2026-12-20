"""1:1:1 identity binding.

An identity is a tuple of account, fingerprint, and exit. The registry enforces
that no account, fingerprint, or non-empty proxy is shared by two identities.
This is the invariant that keeps long-lived sessions from drifting.
"""

from __future__ import annotations

import threading

from collector.core.errors import BindingConflict
from collector.core.models import Identity


class BindingRegistry:
    """In-memory registry with strict uniqueness checks."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_identity: dict[str, Identity] = {}
        self._account_owner: dict[str, str] = {}
        self._fingerprint_owner: dict[str, str] = {}
        self._proxy_owner: dict[str, str] = {}

    def register(self, identity: Identity) -> None:
        with self._lock:
            if identity.identity_id in self._by_identity:
                raise BindingConflict(
                    f"identity {identity.identity_id!r} is already registered"
                )
            if identity.account_id in self._account_owner:
                raise BindingConflict(
                    f"account {identity.account_id!r} is already bound to "
                    f"{self._account_owner[identity.account_id]!r}"
                )
            if identity.fingerprint_id in self._fingerprint_owner:
                raise BindingConflict(
                    f"fingerprint {identity.fingerprint_id!r} is already bound "
                    f"to {self._fingerprint_owner[identity.fingerprint_id]!r}"
                )
            if identity.proxy_url and identity.proxy_url in self._proxy_owner:
                raise BindingConflict(
                    f"proxy {identity.proxy_url!r} is already bound to "
                    f"{self._proxy_owner[identity.proxy_url]!r}"
                )

            self._by_identity[identity.identity_id] = identity
            self._account_owner[identity.account_id] = identity.identity_id
            self._fingerprint_owner[identity.fingerprint_id] = (
                identity.identity_id
            )
            if identity.proxy_url:
                self._proxy_owner[identity.proxy_url] = identity.identity_id

    def get(self, identity_id: str) -> Identity:
        with self._lock:
            try:
                return self._by_identity[identity_id]
            except KeyError as exc:
                raise KeyError(f"unknown identity {identity_id!r}") from exc

    def all(self) -> list[Identity]:
        with self._lock:
            return list(self._by_identity.values())

    def __len__(self) -> int:
        with self._lock:
            return len(self._by_identity)
