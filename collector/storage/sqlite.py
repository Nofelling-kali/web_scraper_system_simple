"""SQLite storage with WAL mode and serialized writes.

SQLite is used in the demo because it is dependency-free and concurrency-safe
when writes are serialized. The interface is small enough to swap for
PostgreSQL or MongoDB in production.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from collections.abc import Mapping
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any

from collector.core.errors import StorageError


class SqliteStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._closed = False
        try:
            self._conn = sqlite3.connect(
                str(self.path), check_same_thread=False, timeout=5.0
            )
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA synchronous=NORMAL")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS raw (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    url TEXT NOT NULL,
                    status INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    fetched_at REAL NOT NULL,
                    engine TEXT NOT NULL DEFAULT 'unknown'
                )
                """
            )
            # Forward migration for databases created before engine provenance
            # was recorded.
            raw_columns = {
                row[1]
                for row in self._conn.execute("PRAGMA table_info(raw)")
            }
            if "engine" not in raw_columns:
                self._conn.execute(
                    "ALTER TABLE raw ADD COLUMN engine TEXT NOT NULL "
                    "DEFAULT 'unknown'"
                )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS clean (
                    user_id TEXT PRIMARY KEY,
                    nickname TEXT NOT NULL,
                    bio TEXT NOT NULL,
                    followers INTEGER NOT NULL,
                    cleaned_at REAL NOT NULL
                )
                """
            )
            self._conn.commit()
        except sqlite3.Error as exc:
            raise StorageError(f"failed to open {self.path}: {exc}") from exc

    def save_raw(self, record: Mapping[str, Any]) -> None:
        record = _as_mapping(record)
        payload = json.dumps(
            record.get("payload"), ensure_ascii=False, default=str
        )
        with self._lock:
            try:
                self._conn.execute(
                    """
                    INSERT INTO raw(
                        task_id, url, status, payload, fetched_at, engine
                    )
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(record["task_id"]),
                        str(record["url"]),
                        int(record["status"]),
                        payload,
                        float(record["fetched_at"]),
                        str(record.get("engine", "unknown")),
                    ),
                )
                self._conn.commit()
            except (KeyError, TypeError, ValueError, sqlite3.Error) as exc:
                raise StorageError(f"failed to save raw record: {exc}") from exc

    def save_clean(self, record: Mapping[str, Any]) -> None:
        record = _as_mapping(record)
        with self._lock:
            try:
                self._conn.execute(
                    """
                    INSERT INTO clean(user_id, nickname, bio, followers, cleaned_at)
                    VALUES (?, ?, ?, ?, ?)
                    ON CONFLICT(user_id) DO UPDATE SET
                        nickname = excluded.nickname,
                        bio = excluded.bio,
                        followers = excluded.followers,
                        cleaned_at = excluded.cleaned_at
                    """,
                    (
                        str(record["user_id"]),
                        str(record["nickname"]),
                        str(record["bio"]),
                        int(record["followers"]),
                        float(record.get("cleaned_at", 0.0)),
                    ),
                )
                self._conn.commit()
            except (KeyError, TypeError, ValueError, sqlite3.Error) as exc:
                raise StorageError(f"failed to save clean record: {exc}") from exc

    def count_raw(self) -> int:
        with self._lock:
            try:
                row = self._conn.execute("SELECT COUNT(*) FROM raw").fetchone()
            except sqlite3.Error as exc:
                raise StorageError(f"failed to count raw records: {exc}") from exc
        return int(row[0]) if row else 0

    def count_clean(self) -> int:
        with self._lock:
            try:
                row = self._conn.execute("SELECT COUNT(*) FROM clean").fetchone()
            except sqlite3.Error as exc:
                raise StorageError(f"failed to count clean records: {exc}") from exc
        return int(row[0]) if row else 0

    def fetch_raw(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock:
            try:
                rows = self._conn.execute(
                    """
                    SELECT task_id, url, status, payload, fetched_at, engine
                    FROM raw ORDER BY id DESC LIMIT ?
                    """,
                    (int(limit),),
                ).fetchall()
            except sqlite3.Error as exc:
                raise StorageError(f"failed to read raw records: {exc}") from exc
        return [
            {
                "task_id": row[0],
                "url": row[1],
                "status": row[2],
                "payload": json.loads(row[3]),
                "fetched_at": row[4],
                "engine": row[5],
            }
            for row in rows
        ]

    def fetch_clean(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock:
            try:
                rows = self._conn.execute(
                    """
                    SELECT user_id, nickname, bio, followers, cleaned_at
                    FROM clean ORDER BY cleaned_at DESC LIMIT ?
                    """,
                    (int(limit),),
                ).fetchall()
            except sqlite3.Error as exc:
                raise StorageError(f"failed to read clean records: {exc}") from exc
        return [
            {
                "user_id": row[0],
                "nickname": row[1],
                "bio": row[2],
                "followers": row[3],
                "cleaned_at": row[4],
            }
            for row in rows
        ]

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._conn.close()


def _as_mapping(record: Mapping[str, Any] | Any) -> Mapping[str, Any]:
    if is_dataclass(record):
        return asdict(record)
    if isinstance(record, Mapping):
        return record
    raise StorageError(f"record must be a mapping, got {type(record).__name__}")
