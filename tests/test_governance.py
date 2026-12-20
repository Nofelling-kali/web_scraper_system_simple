"""Governance: cleaning, validation, and deduplication."""

from __future__ import annotations

import unittest

from collector.core.errors import ValidationError
from collector.governance.pipeline import GovernancePipeline


class GovernanceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.pipeline = GovernancePipeline(max_bio_length=10)

    def test_cleans_nested_payload(self) -> None:
        record = self.pipeline.process(
            {
                "data": {
                    "user_id": " u1 ",
                    "nickname": " Alice ",
                    "bio": "line one\n  line two",
                    "followers": "1200",
                }
            }
        )
        assert record is not None
        self.assertEqual(record["user_id"], "u1")
        self.assertEqual(record["nickname"], "Alice")
        self.assertEqual(record["bio"], "line one l")
        self.assertEqual(record["followers"], 1200)

    def test_duplicate_returns_none(self) -> None:
        payload = {
            "user_id": "u1",
            "nickname": "Alice",
            "bio": "hello",
            "followers": 1,
        }
        self.assertIsNotNone(self.pipeline.process(payload))
        self.assertIsNone(self.pipeline.process(payload))
        self.assertEqual(
            self.pipeline._metrics.snapshot()["counters"]["governance.duplicates"],
            1,
        )

    def test_boolean_followers_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            self.pipeline.process(
                {
                    "user_id": "u1",
                    "nickname": "Alice",
                    "followers": True,
                }
            )

    def test_missing_nickname_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            self.pipeline.process(
                {"user_id": "u1", "bio": "hello", "followers": 1}
            )

    def test_non_mapping_is_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            self.pipeline.process(["not", "a", "mapping"])

    def test_process_batch_skips_invalid_and_duplicate(self) -> None:
        valid = {
            "user_id": "u1",
            "nickname": "Alice",
            "bio": "hello",
            "followers": 1,
        }
        invalid = {
            "user_id": "u2",
            "nickname": "Bob",
            "bio": "hello",
            "followers": "nope",
        }
        output = self.pipeline.process_batch([valid, invalid, valid])
        self.assertEqual([item["user_id"] for item in output], ["u1"])


if __name__ == "__main__":
    unittest.main()
