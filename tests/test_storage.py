"""Storage adapters: SQLite and append-only JSONL."""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from pathlib import Path

from collector.core.errors import StorageError
from collector.storage.jsonl import JsonlStore
from collector.storage.sqlite import SqliteStore


def raw_record(task_id: str = "task-1") -> dict[str, object]:
    return {
        "task_id": task_id,
        "url": "http://example.com/p?user_id=u1",
        "status": 200,
        "payload": {"user_id": "u1", "nickname": "Alice"},
        "fetched_at": 1_700_000_000.0,
        "engine": "http",
    }


def clean_record(user_id: str = "u1") -> dict[str, object]:
    return {
        "user_id": user_id,
        "nickname": "Alice",
        "bio": "hello",
        "followers": 1,
        "cleaned_at": 1_700_000_001.0,
    }


class SqliteStoreTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.path = Path(self.tempdir.name) / "test.db"
        self.store = SqliteStore(self.path)

    def tearDown(self) -> None:
        self.store.close()
        self.tempdir.cleanup()

    def test_saves_raw_and_clean_records(self) -> None:
        self.store.save_raw(raw_record())
        self.store.save_clean(clean_record())
        self.assertEqual(self.store.count_raw(), 1)
        self.assertEqual(self.store.count_clean(), 1)
        raw = self.store.fetch_raw()
        self.assertEqual(raw[0]["engine"], "http")
        self.assertEqual(raw[0]["payload"]["user_id"], "u1")

    def test_migrates_legacy_raw_table_without_engine_column(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir:
            path = Path(tempdir) / "legacy.db"
            conn = sqlite3.connect(str(path))
            conn.execute(
                """
                CREATE TABLE raw (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    url TEXT NOT NULL,
                    status INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    fetched_at REAL NOT NULL
                )
                """
            )
            conn.commit()
            conn.close()

            store = SqliteStore(path)
            try:
                store.save_raw(raw_record())
                self.assertEqual(store.fetch_raw()[0]["engine"], "http")
            finally:
                store.close()

    def test_clean_records_are_upserted_by_user_id(self) -> None:
        self.store.save_clean(clean_record("u1"))
        self.store.save_clean({**clean_record("u1"), "followers": 99})
        self.assertEqual(self.store.count_clean(), 1)
        rows = self.store.fetch_clean()
        self.assertEqual(rows[0]["followers"], 99)

    def test_invalid_raw_record_raises_storage_error(self) -> None:
        with self.assertRaises(StorageError):
            self.store.save_raw({"task_id": "task-1"})

    def test_survives_reopen(self) -> None:
        self.store.save_raw(raw_record())
        self.store.close()
        reopened = SqliteStore(self.path)
        try:
            self.assertEqual(reopened.count_raw(), 1)
        finally:
            reopened.close()
        self.store = SqliteStore(self.path)


class JsonlStoreTests(unittest.TestCase):
    def test_append_only_files_persist(self) -> None:
        with tempfile.TemporaryDirectory() as tempdir:
            store = JsonlStore(tempdir)
            store.save_raw(raw_record())
            store.save_clean(clean_record())
            self.assertEqual(store.count_raw(), 1)
            self.assertEqual(store.count_clean(), 1)

            reopened = JsonlStore(tempdir)
            self.assertEqual(reopened.count_raw(), 1)
            self.assertEqual(reopened.count_clean(), 1)
            self.assertEqual(
                len(Path(tempdir, "raw.jsonl").read_text(encoding="utf-8").splitlines()),
                1,
            )
            self.assertEqual(reopened.fetch_clean()[0]["user_id"], "u1")


if __name__ == "__main__":
    unittest.main()
