"""Shared primitives: configuration, errors, models, logging, URL helpers."""

from .config import Settings
from .errors import (
    BindingConflict,
    BrowserRequired,
    ChallengeRequired,
    CollectorError,
    ConfigError,
    EngineError,
    EngineUnavailable,
    FetchError,
    RetryableFetchError,
    SigningError,
    StorageError,
    ValidationError,
)
from .models import Identity, RawRecord, Task, TaskStatus

__all__ = [
    "BindingConflict",
    "BrowserRequired",
    "ChallengeRequired",
    "CollectorError",
    "ConfigError",
    "EngineError",
    "EngineUnavailable",
    "FetchError",
    "Identity",
    "RawRecord",
    "RetryableFetchError",
    "Settings",
    "SigningError",
    "StorageError",
    "Task",
    "TaskStatus",
    "ValidationError",
]
