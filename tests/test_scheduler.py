"""Bounded scheduler: ordering, failure isolation, and backpressure."""

from __future__ import annotations

import queue
import threading
import time
import unittest

from collector.core.models import Task, TaskStatus
from collector.orchestration.scheduler import Scheduler


class SchedulerTests(unittest.TestCase):
    def test_processes_all_tasks(self) -> None:
        seen: list[str] = []
        lock = threading.Lock()

        def handle(task: Task) -> str:
            with lock:
                seen.append(task.target)
            time.sleep(0.005)
            return task.target

        scheduler = Scheduler(handle, concurrency=4, queue_size=16)
        scheduler.start()
        try:
            tasks = [Task(task_id=f"task-{i}", target=f"u{i}") for i in range(20)]
            for task in tasks:
                scheduler.submit(task)
        finally:
            scheduler.close()

        self.assertEqual(len(seen), 20)
        self.assertTrue(all(task.status is TaskStatus.SUCCEEDED for task in tasks))

    def test_one_failure_does_not_stop_the_pool(self) -> None:
        def handle(task: Task) -> str:
            if task.target == "bad":
                raise RuntimeError("boom")
            return task.target

        scheduler = Scheduler(handle, concurrency=2, queue_size=8)
        scheduler.start()
        tasks = [
            Task(task_id="task-1", target="u1"),
            Task(task_id="task-2", target="bad"),
            Task(task_id="task-3", target="u3"),
        ]
        for task in tasks:
            scheduler.submit(task)
        scheduler.close()

        self.assertEqual(tasks[0].status, TaskStatus.SUCCEEDED)
        self.assertEqual(tasks[1].status, TaskStatus.FAILED)
        self.assertIn("RuntimeError", tasks[1].error or "")
        self.assertEqual(tasks[2].status, TaskStatus.SUCCEEDED)

    def test_submit_before_start_is_rejected(self) -> None:
        scheduler = Scheduler(lambda task: None, concurrency=1, queue_size=1)
        with self.assertRaises(RuntimeError):
            scheduler.submit(Task(task_id="task-1", target="u1"))

    def test_full_queue_applies_backpressure(self) -> None:
        started = threading.Event()
        release = threading.Event()

        def handle(task: Task) -> None:
            started.set()
            release.wait(timeout=5.0)

        scheduler = Scheduler(handle, concurrency=1, queue_size=1)
        scheduler.start()
        try:
            scheduler.submit(Task(task_id="task-1", target="u1"))
            self.assertTrue(started.wait(timeout=2.0))
            scheduler.submit(Task(task_id="task-2", target="u2"))
            with self.assertRaises(queue.Full):
                scheduler.submit(
                    Task(task_id="task-3", target="u3"), timeout=0.05
                )
        finally:
            release.set()
            scheduler.close()


if __name__ == "__main__":
    unittest.main()
