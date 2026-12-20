"""A small identity lease pool.

Each in-flight task leases exactly one identity and returns it when done. This
keeps the account/fingerprint/proxy tuple stable for the lifetime of a task.
"""

from __future__ import annotations

import queue
from collections.abc import Iterable, Iterator
from contextlib import contextmanager

from collector.core.models import Identity


class IdentityPool:
    def __init__(self, identities: Iterable[Identity]) -> None:
        items = list(identities)
        if not items:
            raise ValueError("identity pool must not be empty")
        self._queue: queue.Queue[Identity] = queue.Queue()
        for identity in items:
            self._queue.put(identity)
        self._size = len(items)

    @property
    def size(self) -> int:
        return self._size

    @contextmanager
    def lease(self, timeout: float = 5.0) -> Iterator[Identity]:
        try:
            identity = self._queue.get(timeout=timeout)
        except queue.Empty as exc:
            raise TimeoutError(
                "no identity available within the lease timeout"
            ) from exc
        try:
            yield identity
        finally:
            self._queue.put(identity)
