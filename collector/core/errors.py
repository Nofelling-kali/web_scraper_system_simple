"""Typed errors used across the collector.

Keeping error types small and explicit makes retry policy and task status
decisions readable: only ``RetryableFetchError`` is retried by the fetch layer.
"""

from __future__ import annotations


class CollectorError(Exception):
    """Base class for all collector errors."""


class ConfigError(CollectorError):
    """Invalid or missing configuration."""


class SigningError(CollectorError):
    """A signer could not produce request parameters."""


class FetchError(CollectorError):
    """A request failed in a non-retryable way (or exhausted retries)."""

    def __init__(self, message: str, *, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class EngineError(CollectorError):
    """An engine could not produce a usable result."""


class EngineUnavailable(EngineError):
    """A fallback engine (for example a browser backend) failed to deliver."""


class ChallengeRequired(EngineError):
    """The fast engine received a site challenge that needs the fallback."""

    def __init__(self, message: str, *, status: int = 403) -> None:
        super().__init__(message)
        self.status = status


class BrowserRequired(EngineError):
    """The fast engine received a page that only a browser can render.

    This is deliberately narrower than a generic parse error: it is raised
    only for a positive HTML/render-shell signal (for example ``200
    text/html``), never merely because JSON was malformed.
    """

    def __init__(
        self,
        message: str,
        *,
        status: int = 200,
        reason: str = "html_shell",
    ) -> None:
        super().__init__(message)
        self.status = status
        self.reason = reason


class RetryableFetchError(FetchError):
    """A transient failure that the retry policy may attempt again."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message, status=status)
        self.retry_after = retry_after


class ValidationError(CollectorError):
    """A record did not satisfy the governance contract."""


class BindingConflict(CollectorError):
    """An identity violates the 1:1:1 account/fingerprint/proxy binding."""


class StorageError(CollectorError):
    """A storage backend failed."""
