"""End-to-end demo: local mock site → CollectorApp → report.

Run from the repository root:

    python -m demo.run_demo
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from collector.app import CollectorApp
from collector.core.config import Settings
from collector.core.logging import configure_logging
from collector.storage.sqlite import SqliteStore
from demo.mock_server import CANVAS_USER, start_server, stop_server

DEFAULT_USERS = "u1001,u1002,u1003,u1004,u1005,u1006,u_bad"


def build_parser(settings: Settings | None = None) -> argparse.ArgumentParser:
    settings = settings or Settings()
    parser = argparse.ArgumentParser(
        description="Run the Atlas Collector local demo."
    )
    parser.add_argument(
        "--users",
        default=None,
        help=(
            "comma-separated user ids "
            f"(default: {DEFAULT_USERS}; {CANVAS_USER} is added by --with-canvas)"
        ),
    )
    parser.add_argument(
        "--with-canvas",
        action="store_true",
        help=(
            f"include the Canvas WebGUI user {CANVAS_USER}; use with "
            "--browser-backend playwright"
        ),
    )
    parser.add_argument("--concurrency", type=int, default=settings.concurrency)
    parser.add_argument("--queue-size", type=int, default=settings.queue_size)
    parser.add_argument("--rate", type=float, default=settings.rate_per_second)
    parser.add_argument("--max-retries", type=int, default=settings.max_retries)
    parser.add_argument("--db", default=str(settings.storage_path))
    parser.add_argument("--secret", default=settings.signer_secret)
    parser.add_argument("--log-level", default=settings.log_level)
    parser.add_argument(
        "--browser-startup",
        type=float,
        default=0.05,
        help=(
            "simulated browser startup seconds for the simulated backend "
            "(default: %(default)s)"
        ),
    )
    parser.add_argument(
        "--browser-backend",
        choices=("simulated", "playwright"),
        default="simulated",
        help=(
            "browser fallback backend: zero-dependency simulator or optional "
            "Playwright Chromium (default: %(default)s)"
        ),
    )
    parser.add_argument(
        "--browser-channel",
        default=None,
        help=(
            "optional installed browser channel for Playwright, e.g. chrome "
            "or msedge (default: Playwright's bundled Chromium)"
        ),
    )
    parser.add_argument("--json-logs", action="store_true")
    parser.add_argument(
        "--keep-db",
        action="store_true",
        help="append to an existing database instead of resetting it",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="print a machine-readable summary at the end",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    settings = Settings.from_env()
    args = build_parser(settings).parse_args(argv)
    configure_logging(args.log_level, json_logs=args.json_logs)

    db_path = Path(args.db)
    if not args.keep_db:
        _remove_sqlite_files(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)

    server = None
    server_thread = None
    store: SqliteStore | None = None
    try:
        server, server_thread, base_url = start_server(args.secret)
        store = SqliteStore(db_path)
        app = CollectorApp(
            base_url=base_url,
            storage=store,
            secret=args.secret,
            concurrency=args.concurrency,
            queue_size=args.queue_size,
            rate_per_second=args.rate,
            max_retries=args.max_retries,
            timeout=settings.timeout,
            browser_startup=args.browser_startup,
            browser_backend=args.browser_backend,
            browser_channel=args.browser_channel,
        )
        with app:
            users_source = args.users if args.users is not None else DEFAULT_USERS
            users = [
                item.strip() for item in users_source.split(",") if item.strip()
            ]
            if args.with_canvas and CANVAS_USER not in users:
                users.append(CANVAS_USER)
            tasks = app.run(users)
            summary = app.summary(tasks)
            if args.json:
                print(json.dumps(summary, ensure_ascii=False, indent=2))
            else:
                _print_report(summary)
            task_summary = summary["tasks"]
            assert isinstance(task_summary, dict)
            return 0 if task_summary["succeeded"] > 0 else 1
    finally:
        if store is not None:
            store.close()
        if server is not None and server_thread is not None:
            stop_server(server, server_thread)


def _print_report(summary: dict[str, object]) -> None:
    tasks = summary["tasks"]
    assert isinstance(tasks, dict)
    print("=== tasks ===")
    for item in tasks["items"]:  # type: ignore[index]
        assert isinstance(item, dict)
        suffix = f"  error={item['error']}" if item["error"] else ""
        engine = item.get("engine") or "-"
        print(
            f"{item['task_id']:<8} {item['target']:<8} "
            f"{item['status']:<10} engine={engine:<8} "
            f"attempts={item['attempts']}{suffix}"
        )

    print("\n=== storage ===")
    storage = summary["storage"]
    assert isinstance(storage, dict)
    print(f"raw={storage['raw']}  clean={storage['clean']}")
    print("sample clean records:")
    for record in storage["sample"]:  # type: ignore[index]
        print(f"  {record}")

    print("\n=== engines ===")
    metrics = summary["metrics"]
    assert isinstance(metrics, dict)
    counters = metrics["counters"]
    assert isinstance(counters, dict)
    print(
        "http:    "
        f"attempts={counters.get('engine.http.requests', 0):g} "
        f"success={counters.get('engine.http.success', 0):g} "
        f"challenges={counters.get('engine.http.challenge', 0):g} "
        f"browser_required={counters.get('engine.http.browser_required', 0):g} "
        f"bypassed={counters.get('engine.http.bypassed', 0):g} "
        f"errors={counters.get('engine.http.error', 0):g} "
        f"short_circuit={counters.get('engine.http.short_circuit', 0):g}"
    )
    print(
        "browser: "
        f"fallbacks={counters.get('engine.fallback.used', 0):g} "
        f"success={counters.get('engine.browser.success', 0):g} "
        f"errors={counters.get('engine.browser.error', 0):g}"
    )

    print("\n=== metrics ===")
    print(summary["metrics_report"])


def _remove_sqlite_files(path: Path) -> None:
    for candidate in (
        path,
        Path(str(path) + "-wal"),
        Path(str(path) + "-shm"),
    ):
        if candidate.exists():
            candidate.unlink()


if __name__ == "__main__":
    raise SystemExit(main())
