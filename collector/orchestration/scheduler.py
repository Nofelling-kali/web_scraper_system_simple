"""A bounded worker pool with backpressure.

Tasks are submitted to a fixed-size queue. When the queue is full, ``submit``
blocks (up to a timeout), which propagates pressure back to the producer
instead of letting memory grow without bound.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable

from collector.core.models import Task, TaskStatus
from collector.observability.metrics import Metrics

logger = logging.getLogger(__name__)


class Scheduler:
    def __init__(
        self,
        handler: Callable[[Task], object],
        *,
        concurrency: int = 4,
        queue_size: int = 32,
        metrics: Metrics | None = None,
        poll_interval: float = 0.05,
    ) -> None:
        if concurrency < 1:
            raise ValueError("concurrency must be >= 1")
        if queue_size < 1:
            raise ValueError("queue_size must be >= 1")

        self._handler = handler
        self._concurrency = concurrency
        self._poll_interval = poll_interval
        self._queue: queue.Queue[Task] = queue.Queue(maxsize=queue_size)
        self._stop = threading.Event()
        self._metrics = metrics or Metrics()
        self._threads = [
            threading.Thread(
                target=self._worker,
                name=f"collector-worker-{index}",
                daemon=False,
            )
            for index in range(concurrency)
        ]
        self._started = False

    def start(self) -> None:
        if self._started:
            return
        self._started = True
        for thread in self._threads:
            thread.start()

    def submit(self, task: Task, *, timeout: float = 5.0) -> None:
        if not self._started:
            raise RuntimeError("scheduler is not started")
        self._queue.put(task, timeout=timeout)
        self._metrics.incr("tasks.submitted")
        self._metrics.gauge("queue.depth", self._queue.qsize())

    def drain(self) -> None:
        """Block until every submitted task has been marked done."""

        self._queue.join()

    def shutdown(self, *, wait: bool = True) -> None:
        self._stop.set()
        if wait:
            for thread in self._threads:
                thread.join(timeout=5.0)

    def close(self) -> None:
        """Drain pending work, then stop all workers."""

        if not self._started:
            self.start()
        self.drain()
        self.shutdown()

    def _worker(self) -> None:
        while not self._stop.is_set():
            try:
                task = self._queue.get(timeout=self._poll_interval)
            except queue.Empty:
                continue

            started = time.perf_counter()
            try:
                task.status = TaskStatus.RUNNING
                task.attempts += 1
                self._metrics.incr("tasks.started")
                task.result = self._handler(task)
                task.status = TaskStatus.SUCCEEDED
                self._metrics.incr("tasks.succeeded")
            except Exception as exc:  # noqa: BLE001 - task boundary
                task.status = TaskStatus.FAILED
                task.error = f"{type(exc).__name__}: {exc}"
                self._metrics.incr("tasks.failed")
                logger.error(
                    "task %s failed for %s: %s",
                    task.task_id,
                    task.target,
                    task.error,
                )
                logger.debug("task failure detail", exc_info=True)
            finally:
                self._metrics.observe(
                    "tasks.latency", time.perf_counter() - started
                )
                self._queue.task_done()
                self._metrics.gauge("queue.depth", self._queue.qsize())
