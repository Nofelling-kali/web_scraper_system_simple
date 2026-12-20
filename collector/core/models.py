"""Small, dependency-free domain models shared by all layers."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


@dataclass(frozen=True)
class Identity:
    """A single account/fingerprint/exit binding.

    The three identifiers are intentionally separate. ``proxy_url`` may be an
    empty string to mean "direct connection"; non-empty proxy URLs are unique
    per identity.
    """

    identity_id: str
    account_id: str
    fingerprint_id: str
    proxy_url: str = ""


class TaskStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


@dataclass
class Task:
    """A unit of work submitted to the scheduler."""

    task_id: str
    target: str
    params: dict[str, Any] = field(default_factory=dict)
    status: TaskStatus = TaskStatus.PENDING
    attempts: int = 0
    error: str | None = None
    result: Any = None


@dataclass
class RawRecord:
    """An immutable snapshot of what the remote endpoint returned."""

    task_id: str
    url: str
    status: int
    payload: Any
    fetched_at: float
