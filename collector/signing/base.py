"""Signer contract.

A production adapter is intentionally not included. Implement this protocol in
a private package or inject a provider at deployment time.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from collector.core.models import Identity


class Signer(Protocol):
    """Produce query parameters that authenticate a request."""

    def sign(
        self, url: str, *, identity: Identity | None = None
    ) -> Mapping[str, str]:
        """Return parameters to append to ``url``.

        Implementations should be deterministic for a given URL, identity, and
        timestamp. They must not mutate global state.
        """
