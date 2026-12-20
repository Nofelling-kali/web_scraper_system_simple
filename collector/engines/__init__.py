"""Dual-engine execution: fast HTTP path and browser fallback."""

from .base import Engine, EngineResult
from .breaker import CircuitBreaker
from .browser import BrowserBackend, BrowserEngine, SimulatedBrowserBackend
from .http import HttpEngine
from .playwright_browser import PlaywrightChromiumBackend
from .router import DualEngineRouter

__all__ = [
    "BrowserBackend",
    "BrowserEngine",
    "CircuitBreaker",
    "DualEngineRouter",
    "Engine",
    "EngineResult",
    "HttpEngine",
    "PlaywrightChromiumBackend",
    "SimulatedBrowserBackend",
]
