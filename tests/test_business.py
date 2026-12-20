"""Business-layer target adapters."""

from __future__ import annotations

import unittest

from collector.business import ProfileTarget


class ProfileTargetTests(unittest.TestCase):
    def test_builds_encoded_url(self) -> None:
        target = ProfileTarget("http://127.0.0.1:8080/")
        self.assertEqual(
            target.url_for("user name/1"),
            "http://127.0.0.1:8080/api/profile?user_id=user%20name%2F1",
        )

    def test_custom_path(self) -> None:
        target = ProfileTarget("http://127.0.0.1:8080", path="/v2/users")
        self.assertEqual(
            target.url_for("u1"),
            "http://127.0.0.1:8080/v2/users?user_id=u1",
        )

    def test_task_carries_url_parameter(self) -> None:
        target = ProfileTarget("http://127.0.0.1:8080")
        task = target.task("task-7", "u1001")
        self.assertEqual(task.task_id, "task-7")
        self.assertEqual(task.target, "u1001")
        self.assertEqual(
            task.params["url"],
            "http://127.0.0.1:8080/api/profile?user_id=u1001",
        )
        self.assertFalse(task.params["requires_browser"])

    def test_task_carries_declared_browser_requirement(self) -> None:
        target = ProfileTarget(
            "http://127.0.0.1:8080",
            browser_required_targets=frozenset({"u_webgui"}),
        )
        self.assertTrue(target.requires_browser("u_webgui"))
        self.assertFalse(target.requires_browser("u1001"))
        self.assertTrue(target.task("task-1", "u_webgui").params["requires_browser"])
        self.assertFalse(target.task("task-2", "u1001").params["requires_browser"])


if __name__ == "__main__":
    unittest.main()
