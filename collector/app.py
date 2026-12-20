"""Application service and composition root.

Only this module knows how the layers are assembled:

    business (URL shape)
      → orchestration (bounded worker pool)
      → identity (1:1:1 lease)
      → engines (HTTP fast path + browser fallback)
          → fetch (sign → rate limit → transport → retry)
      → governance (parse → clean → validate → dedupe)
      → storage (raw + clean, engine provenance)
      + observability (metrics) attached at every layer

Everything else depends on small contracts. Swapping a storage backend,
signer, transport, or browser backend never requires editing the scheduler,
router, governance pipeline, or this service's public surface.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Sequence
from typing import Any

from collector.business import ProfileTarget
from collector.core.errors import ValidationError
from collector.core.models import Identity, Task, TaskStatus
from collector.engines import (
    BrowserEngine,
    DualEngineRouter,
    HttpEngine,
    PlaywrightChromiumBackend,
    SimulatedBrowserBackend,
)
from collector.engines.base import EngineResult
from collector.engines.breaker import CircuitBreaker
from collector.fetch.client import FetchClient
from collector.fetch.limiter import TokenBucket
from collector.fetch.transport import UrllibTransport
from collector.governance.pipeline import GovernancePipeline
from collector.identity.binding import BindingRegistry
from collector.identity.pool import IdentityPool
from collector.observability.metrics import Metrics
from collector.orchestration.scheduler import Scheduler
from collector.signing.mock import MockSigner
from collector.storage.base import Storage

# Placeholder exits only. The demo transport never dials them; they exist to
# exercise the 1:1:1 binding invariant with synthetic identities.
DEFAULT_IDENTITIES: tuple[Identity, ...] = (
    Identity(
        identity_id="identity-1",
        account_id="account-1",
        fingerprint_id="fingerprint-1",
        proxy_url="socks5://127.0.0.1:19001",
    ),
    Identity(
        identity_id="identity-2",
        account_id="account-2",
        fingerprint_id="fingerprint-2",
        proxy_url="socks5://127.0.0.1:19002",
    ),
)


class CollectorApp:
    """Wires the collector layers and exposes a small task API.

    Use it as a context manager so the scheduler is drained and storage is
    closed even when a run fails::

        with CollectorApp(base_url=..., storage=store) as app:
            tasks = app.run(["u1001", "u1004"])
            summary = app.summary(tasks)
    """

    def __init__(
        self,
        *,
        base_url: str,
        storage: Storage,
        secret: str = "demo-secret-change-me",
        concurrency: int = 4,
        queue_size: int = 32,
        rate_per_second: float = 8.0,
        max_retries: int = 3,
        timeout: float = 5.0,
        browser_startup: float = 0.05,
        browser_backend: str = "simulated",
        browser_channel: str | None = None,
        browser_timeout: float = 20.0,
        identities: Sequence[Identity] | None = None,
        target: ProfileTarget | None = None,
        metrics: Metrics | None = None,
        breaker: CircuitBreaker | None = None,
    ) -> None:
        if browser_backend not in ("simulated", "playwright"):
            raise ValueError(
                "browser_backend must be 'simulated' or 'playwright'"
            )
        self.metrics = metrics or Metrics()
        self.storage = storage
        self.target = target or ProfileTarget(base_url)

        registry = BindingRegistry()
        for identity in identities if identities is not None else DEFAULT_IDENTITIES:
            registry.register(identity)
        self._pool = IdentityPool(registry.all())

        signer = MockSigner(secret)
        client = FetchClient(
            UrllibTransport(),
            signer,
            TokenBucket(rate_per_second),
            max_retries=max_retries,
            timeout=timeout,
            metrics=self.metrics,
        )
        if browser_backend == "simulated":
            backend = SimulatedBrowserBackend(
                signer,
                startup_delay=browser_startup,
                timeout=timeout,
            )
        else:
            backend = PlaywrightChromiumBackend(
                signer,
                channel=browser_channel,
                timeout=browser_timeout,
            )
        self._router = DualEngineRouter(
            HttpEngine(client),
            BrowserEngine(backend),
            metrics=self.metrics,
            breaker=breaker,
        )
        self._governance = GovernancePipeline(metrics=self.metrics)
        self._scheduler = Scheduler(
            self._handle,
            concurrency=concurrency,
            queue_size=queue_size,
            metrics=self.metrics,
        )
        self._scheduler.start()
        self._closed = False

    def submit(self, task: Task, *, timeout: float = 5.0) -> None:
        """Submit one task; blocks (backpressure) when the queue is full."""

        self._scheduler.submit(task, timeout=timeout)

    def run(self, user_ids: Iterable[str]) -> list[Task]:
        """Create and submit one task per user id, then wait for completion."""

        tasks: list[Task] = []
        for index, user_id in enumerate(user_ids, start=1):
            task = self.target.task(f"task-{index}", user_id)
            tasks.append(task)
            self._scheduler.submit(task)
        self._scheduler.drain()
        return tasks

    def summary(self, tasks: Sequence[Task]) -> dict[str, object]:
        succeeded = sum(1 for task in tasks if task.status == TaskStatus.SUCCEEDED)
        failed = sum(1 for task in tasks if task.status == TaskStatus.FAILED)
        return {
            "tasks": {
                "total": len(tasks),
                "succeeded": succeeded,
                "failed": failed,
                "items": [
                    {
                        "task_id": task.task_id,
                        "target": task.target,
                        "status": task.status.value,
                        "attempts": task.attempts,
                        "engine": (
                            task.result.engine
                            if isinstance(task.result, EngineResult)
                            else None
                        ),
                        "error": task.error,
                    }
                    for task in tasks
                ],
            },
            "storage": {
                "raw": self.storage.count_raw(),
                "clean": self.storage.count_clean(),
                "sample": self.storage.fetch_clean(limit=5),
            },
            "metrics": self.metrics.snapshot(),
            "metrics_report": self.metrics.report(),
        }

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._scheduler.close()
        self.storage.close()

    def __enter__(self) -> "CollectorApp":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _handle(self, task: Task) -> EngineResult:
        with self._pool.lease() as identity:
            url = self.target.url_for(task.target)
            result = self._router.fetch(
                url,
                identity=identity,
                requires_browser=bool(
                    task.params.get("requires_browser", False)
                ),
            )
            # Provenance is recorded even when governance rejects the payload.
            task.result = result

            self.storage.save_raw(
                {
                    "task_id": task.task_id,
                    "url": result.url,
                    "status": result.status,
                    "payload": result.payload,
                    "fetched_at": time.time(),
                    "engine": result.engine,
                }
            )

            try:
                cleaned = self._governance.process(result.payload)
            except ValidationError:
                self.metrics.incr("governance.invalid")
                raise

            if cleaned is not None:
                self.storage.save_clean(
                    {**cleaned, "cleaned_at": time.time()}
                )
            return result
