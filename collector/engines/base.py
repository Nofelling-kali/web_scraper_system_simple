"""Engine contract shared by the fast path and the fallback path.

An engine turns a logical URL + identity into a parsed payload. The router
decides *which* engine runs; engines do not know about each other.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from collector.core.models import Identity


@dataclass(frozen=True)
class EngineResult:
    """What an engine returns after a successful fetch."""

    engine: str
    status: int
    url: str
    payload: Any
    elapsed: float


class Engine(Protocol):
    """A fetch engine (HTTP fast path or browser fallback)."""

    name: str

    def fetch(
        self, url: str, *, identity: Identity | None = None
    ) -> EngineResult:
        ...
