"""Storage contract.

Raw and clean records are stored separately. A backend only needs to implement
the methods below; the demo ships with JSONL and SQLite adapters.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol


class Storage(Protocol):
    def save_raw(self, record: Mapping[str, Any]) -> None:
        ...

    def save_clean(self, record: Mapping[str, Any]) -> None:
        ...

    def count_raw(self) -> int:
        ...

    def count_clean(self) -> int:
        ...

    def fetch_clean(self, limit: int = 10) -> list[dict[str, Any]]:
        ...

    def close(self) -> None:
        ...
