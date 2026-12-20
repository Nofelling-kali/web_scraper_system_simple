"""Environment-driven configuration with safe defaults for the demo."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be an integer, got {raw!r}") from exc


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"{name} must be a number, got {raw!r}") from exc


@dataclass(frozen=True)
class Settings:
    """Runtime settings.

    The defaults are deliberately local-only. Nothing here points at a real
    third-party site.
    """

    concurrency: int = 4
    queue_size: int = 32
    rate_per_second: float = 8.0
    max_retries: int = 3
    timeout: float = 5.0
    storage_path: Path = Path("data/demo.db")
    log_level: str = "INFO"
    signer_secret: str = "demo-secret-change-me"

    def __post_init__(self) -> None:
        if self.concurrency < 1:
            raise ValueError("concurrency must be >= 1")
        if self.queue_size < 1:
            raise ValueError("queue_size must be >= 1")
        if self.rate_per_second <= 0:
            raise ValueError("rate_per_second must be > 0")
        if self.max_retries < 1:
            raise ValueError("max_retries must be >= 1")
        if self.timeout <= 0:
            raise ValueError("timeout must be > 0")

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            concurrency=_env_int("COLLECTOR_CONCURRENCY", 4),
            queue_size=_env_int("COLLECTOR_QUEUE_SIZE", 32),
            rate_per_second=_env_float("COLLECTOR_RATE_PER_SECOND", 8.0),
            max_retries=_env_int("COLLECTOR_MAX_RETRIES", 3),
            timeout=_env_float("COLLECTOR_TIMEOUT", 5.0),
            storage_path=Path(
                os.getenv("COLLECTOR_STORAGE_PATH", "data/demo.db")
            ),
            log_level=os.getenv("COLLECTOR_LOG_LEVEL", "INFO"),
            signer_secret=os.getenv(
                "COLLECTOR_SIGNER_SECRET", "demo-secret-change-me"
            ),
        )
