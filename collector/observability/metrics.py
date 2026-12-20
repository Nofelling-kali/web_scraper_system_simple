"""In-process metrics: counters, gauges, and latency summaries."""

from __future__ import annotations

import threading
import time
from collections import defaultdict
from collections.abc import Iterator
from contextlib import contextmanager


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(fraction * (len(ordered) - 1))))
    return ordered[index]


def _summarize(values: list[float]) -> dict[str, float]:
    ordered = sorted(values)
    return {
        "count": float(len(ordered)),
        "min": ordered[0],
        "p50": _percentile(ordered, 0.50),
        "p95": _percentile(ordered, 0.95),
        "max": ordered[-1],
        "mean": sum(ordered) / len(ordered),
    }


class Metrics:
    """Thread-safe metrics registry.

    This is intentionally small: enough to make the demo and benchmarks
    observable without adding a Prometheus/OpenTelemetry dependency.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._counters: dict[str, float] = defaultdict(float)
        self._observations: dict[str, list[float]] = defaultdict(list)
        self._gauges: dict[str, float] = {}

    def incr(self, name: str, value: float = 1.0) -> None:
        with self._lock:
            self._counters[name] += value

    def observe(self, name: str, value: float) -> None:
        with self._lock:
            self._observations[name].append(float(value))

    def gauge(self, name: str, value: float) -> None:
        with self._lock:
            self._gauges[name] = float(value)

    @contextmanager
    def timed(self, name: str) -> Iterator[None]:
        started = time.perf_counter()
        try:
            yield
        finally:
            self.observe(name, time.perf_counter() - started)

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            counters = dict(self._counters)
            observations = {
                name: _summarize(values)
                for name, values in self._observations.items()
                if values
            }
            gauges = dict(self._gauges)
        return {
            "counters": counters,
            "latencies": observations,
            "gauges": gauges,
        }

    def report(self) -> str:
        snapshot = self.snapshot()
        lines: list[str] = []

        counters = snapshot["counters"]
        assert isinstance(counters, dict)
        if counters:
            lines.append("counters:")
            for name in sorted(counters):
                lines.append(f"  {name} = {counters[name]:g}")

        latencies = snapshot["latencies"]
        assert isinstance(latencies, dict)
        if latencies:
            lines.append("latencies:")
            for name in sorted(latencies):
                stats = latencies[name]
                assert isinstance(stats, dict)
                lines.append(
                    "  {name}: count={count:g} p50={p50:.3f}s "
                    "p95={p95:.3f}s max={max:.3f}s".format(
                        name=name,
                        count=stats["count"],
                        p50=stats["p50"],
                        p95=stats["p95"],
                        max=stats["max"],
                    )
                )

        gauges = snapshot["gauges"]
        assert isinstance(gauges, dict)
        if gauges:
            lines.append("gauges:")
            for name in sorted(gauges):
                lines.append(f"  {name} = {gauges[name]:g}")

        return "\n".join(lines) if lines else "(no metrics recorded)"
