"""Local benchmarks for the collector's hot paths.

Measurements are kept separate:

1. URL canonicalization (pure CPU).
2. Demo HMAC signing (pure CPU, representative of a signing adapter).
3. Fetch pipeline against the local mock site: pooled client vs. a fresh
   client per request, at several concurrency levels.
4. Dual-engine routing: every N-th request targets a protected user, so the
   fast engine is challenged and the router falls back to the browser engine.

Everything runs on loopback. The numbers describe this repository, not a
production site, and should not be compared with vendor benchmarks. The
browser fallback uses ``startup_delay=0.05`` to *simulate* browser startup;
that delay is not a Chromium measurement.
"""

from __future__ import annotations

import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from typing import Callable

from collector.core.models import Identity
from collector.core.urls import canonical_url
from collector.engines import (
    BrowserEngine,
    DualEngineRouter,
    HttpEngine,
    SimulatedBrowserBackend,
)
from collector.fetch.client import FetchClient
from collector.fetch.limiter import TokenBucket
from collector.fetch.transport import UrllibTransport
from collector.observability.metrics import Metrics
from collector.signing.mock import MockSigner, mock_signature
from demo.mock_server import start_server, stop_server

SECRET = "benchmark-secret"
SIGN_URL = "http://example.com/api/profile?user_id=u1001&page=1&sort=desc"
IDENTITY = Identity(
    identity_id="bench-identity",
    account_id="bench-account",
    fingerprint_id="bench-fingerprint",
)
BROWSER_STARTUP_SECONDS = 0.05


def percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(fraction * (len(ordered) - 1))))
    return ordered[index]


@dataclass(frozen=True)
class Latency:
    count: int
    p50_ms: float
    p95_ms: float
    max_ms: float
    mean_ms: float


def summarize(values: list[float]) -> Latency:
    ordered = sorted(values)
    return Latency(
        count=len(ordered),
        p50_ms=percentile(ordered, 0.50) * 1000,
        p95_ms=percentile(ordered, 0.95) * 1000,
        max_ms=ordered[-1] * 1000,
        mean_ms=(sum(ordered) / len(ordered)) * 1000,
    )


def microbenchmark(
    name: str,
    fn: Callable[[], object],
    iterations: int,
) -> dict[str, object]:
    started = time.perf_counter()
    for _ in range(iterations):
        fn()
    elapsed = time.perf_counter() - started
    return {
        "name": name,
        "iterations": iterations,
        "seconds": elapsed,
        "ops_per_second": iterations / elapsed if elapsed else 0.0,
    }


def new_client() -> FetchClient:
    return FetchClient(
        UrllibTransport(),
        MockSigner(SECRET),
        TokenBucket(1_000_000),
        max_retries=1,
        retry_base_delay=0.0,
        retry_max_delay=0.0,
        timeout=5.0,
    )


def _execute(
    count: int,
    concurrency: int,
    one_request: Callable[[int], float],
) -> tuple[list[float], int, float]:
    latencies: list[float] = []
    errors = 0
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=concurrency) as executor:
        futures = [executor.submit(one_request, index) for index in range(count)]
        for future in as_completed(futures):
            try:
                latencies.append(future.result())
            except Exception:  # noqa: BLE001 - benchmark boundary
                errors += 1
    return latencies, errors, time.perf_counter() - started


def _row(
    mode: str,
    concurrency: int,
    requests: int,
    latencies: list[float],
    errors: int,
    elapsed: float,
    fallbacks: int = 0,
) -> dict[str, object]:
    summary = summarize(latencies) if latencies else Latency(0, 0.0, 0.0, 0.0, 0.0)
    return {
        "mode": mode,
        "concurrency": concurrency,
        "requests": requests,
        "errors": errors,
        "fallbacks": fallbacks,
        "wall_seconds": elapsed,
        "requests_per_second": len(latencies) / elapsed if elapsed else 0.0,
        "latency": asdict(summary),
    }


def run_load(
    base_url: str,
    *,
    requests: int,
    concurrency: int,
    pooled: bool,
) -> dict[str, object]:
    url = f"{base_url}/api/profile?user_id=u1001"
    shared = new_client() if pooled else None

    def one_request(_: int) -> float:
        client = shared if shared is not None else new_client()
        started = time.perf_counter()
        response = client.get(url, identity=IDENTITY)
        latency = time.perf_counter() - started
        if response.status != 200:
            raise RuntimeError(f"unexpected status {response.status}")
        return latency

    latencies, errors, elapsed = _execute(requests, concurrency, one_request)
    return _row(
        "pooled" if pooled else "cold",
        concurrency,
        requests,
        latencies,
        errors,
        elapsed,
    )


def run_dual_load(
    base_url: str,
    *,
    requests: int,
    concurrency: int,
    protected_every: int,
) -> dict[str, object]:
    metrics = Metrics()
    signer = MockSigner(SECRET)
    router = DualEngineRouter(
        HttpEngine(new_client()),
        BrowserEngine(
            SimulatedBrowserBackend(
                signer, startup_delay=BROWSER_STARTUP_SECONDS
            )
        ),
        metrics=metrics,
    )

    def one_request(index: int) -> float:
        # Every N-th request hits a protected user; the rest are plain.
        user_id = "u1004" if index % protected_every == 0 else "u1001"
        url = f"{base_url}/api/profile?user_id={user_id}"
        started = time.perf_counter()
        result = router.fetch(url, identity=IDENTITY)
        latency = time.perf_counter() - started
        if result.status != 200:
            raise RuntimeError(f"unexpected status {result.status}")
        return latency

    latencies, errors, elapsed = _execute(requests, concurrency, one_request)
    fallbacks = int(
        metrics.snapshot()["counters"].get("engine.fallback.used", 0.0)
    )
    return _row(
        f"dual(1/{protected_every})",
        concurrency,
        requests,
        latencies,
        errors,
        elapsed,
        fallbacks=fallbacks,
    )


def print_report(
    micro: list[dict[str, object]],
    load: list[dict[str, object]],
) -> None:
    if micro:
        print("== microbenchmarks ==")
        for row in micro:
            print(
                f"{row['name']:<24} {row['iterations']:>8} ops in "
                f"{row['seconds']:.3f}s -> {row['ops_per_second']:,.0f} ops/s"
            )
        print()

    print("== end-to-end (local mock) ==")
    print(
        f"{'mode':<12} {'conc':>4} {'req/s':>9} {'p50 ms':>8} "
        f"{'p95 ms':>8} {'max ms':>8} {'fallbacks':>9} {'errors':>6}"
    )
    for row in load:
        latency = row["latency"]
        assert isinstance(latency, dict)
        print(
            f"{str(row['mode']):<12} {row['concurrency']:>4} "
            f"{row['requests_per_second']:>9.1f} "
            f"{latency['p50_ms']:>8.2f} {latency['p95_ms']:>8.2f} "
            f"{latency['max_ms']:>8.2f} {row['fallbacks']:>9} "
            f"{row['errors']:>6}"
        )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Benchmark the collector.")
    parser.add_argument("--requests", type=int, default=300)
    parser.add_argument(
        "--concurrency",
        default="1,4,8",
        help="comma-separated concurrency levels (default: %(default)s)",
    )
    parser.add_argument(
        "--protected-every",
        type=int,
        default=4,
        help="every Nth dual-engine request targets a protected user",
    )
    parser.add_argument(
        "--skip-micro",
        action="store_true",
        help="skip the CPU microbenchmarks",
    )
    parser.add_argument(
        "--skip-dual",
        action="store_true",
        help="skip the dual-engine benchmark rows",
    )
    parser.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    levels = [int(item) for item in args.concurrency.split(",") if item.strip()]
    if not levels or any(level < 1 for level in levels):
        raise SystemExit("--concurrency must contain positive integers")
    if args.requests < 1:
        raise SystemExit("--requests must be >= 1")
    if args.protected_every < 1:
        raise SystemExit("--protected-every must be >= 1")

    micro: list[dict[str, object]] = []
    if not args.skip_micro:
        micro = [
            microbenchmark(
                "canonical_url",
                lambda: canonical_url(SIGN_URL, exclude=("sig", "ts")),
                200_000,
            ),
            microbenchmark(
                "mock_signature",
                lambda: mock_signature(SECRET, SIGN_URL, "1700000000", "bench"),
                100_000,
            ),
        ]

    server, thread, base_url = start_server(SECRET)
    try:
        warmup = UrllibTransport()
        for _ in range(10):
            warmup.request("GET", f"{base_url}/health")

        load: list[dict[str, object]] = []
        for pooled in (True, False):
            for concurrency in levels:
                load.append(
                    run_load(
                        base_url,
                        requests=args.requests,
                        concurrency=concurrency,
                        pooled=pooled,
                    )
                )
        if not args.skip_dual:
            for concurrency in levels:
                load.append(
                    run_dual_load(
                        base_url,
                        requests=args.requests,
                        concurrency=concurrency,
                        protected_every=args.protected_every,
                    )
                )
    finally:
        stop_server(server, thread)

    if args.json:
        print(
            json.dumps(
                {"microbenchmarks": micro, "end_to_end": load},
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print_report(micro, load)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
