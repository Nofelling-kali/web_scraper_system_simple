"""Synthetic profile target used by the demo, tests, and benchmarks."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote

from collector.core.models import Task


@dataclass(frozen=True)
class ProfileTarget:
    """Turn a user id into the profile URL and a scheduler task.

    Target adapters are deliberately small and stateless: URL construction is
    the only thing that differs between sites, while the scheduler, engines,
    governance, and storage remain target-agnostic.
    """

    base_url: str
    path: str = "/api/profile"
    browser_required_targets: frozenset[str] = frozenset()

    def url_for(self, user_id: str) -> str:
        base = self.base_url.rstrip("/")
        return f"{base}{self.path}?user_id={quote(str(user_id), safe='')}"

    def requires_browser(self, user_id: str) -> bool:
        """Whether the target adapter declares this resource browser-only."""

        return str(user_id) in self.browser_required_targets

    def task(self, task_id: str, user_id: str) -> Task:
        return Task(
            task_id=task_id,
            target=str(user_id),
            params={
                "url": self.url_for(user_id),
                "requires_browser": self.requires_browser(str(user_id)),
            },
        )
