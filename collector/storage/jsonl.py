"""Append-only JSONL storage.

Useful for local demos and debugging because every write is a single line and
the raw/clean split is visible on disk.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from collector.core.errors import StorageError


class JsonlStore:
    def __init__(self, directory: str | Path) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.raw_path = self.directory / "raw.jsonl"
        self.clean_path = self.directory / "clean.jsonl"
        self._lock = threading.Lock()
        self._raw_count = _count_lines(self.raw_path)
        self._clean_count = _count_lines(self.clean_path)

    def save_raw(self, record: Mapping[str, Any]) -> None:
        with self._lock:
            _append_jsonl(self.raw_path, record)
            self._raw_count += 1

    def save_clean(self, record: Mapping[str, Any]) -> None:
        with self._lock:
            _append_jsonl(self.clean_path, record)
            self._clean_count += 1

    def count_raw(self) -> int:
        with self._lock:
            return self._raw_count

    def count_clean(self) -> int:
        with self._lock:
            return self._clean_count

    def fetch_clean(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock:
            if not self.clean_path.exists():
                return []
            try:
                with self.clean_path.open("r", encoding="utf-8") as handle:
                    lines = handle.readlines()
            except OSError as exc:
                raise StorageError(
                    f"failed to read {self.clean_path}: {exc}"
                ) from exc
        records: list[dict[str, Any]] = []
        for line in reversed(lines[-max(0, int(limit)) :]):
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except ValueError as exc:
                raise StorageError(
                    f"corrupt JSONL record in {self.clean_path}: {exc}"
                ) from exc
        return records

    def close(self) -> None:
        return None


def _append_jsonl(path: Path, record: Mapping[str, Any]) -> None:
    try:
        line = json.dumps(record, ensure_ascii=False, default=str)
        with path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError as exc:
        raise StorageError(f"failed to write {path}: {exc}") from exc


def _count_lines(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        with path.open("r", encoding="utf-8") as handle:
            return sum(1 for _ in handle)
    except OSError as exc:
        raise StorageError(f"failed to read {path}: {exc}") from exc
