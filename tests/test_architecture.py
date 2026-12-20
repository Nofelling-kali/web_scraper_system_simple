"""Architecture fitness test: imports may only point down the layer stack.

This is a lightweight guard against the most common form of architecture
erosion: a lower layer importing a higher one "just this once".
"""

from __future__ import annotations

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Lower rank = lower layer. A module may import modules with rank <= its own.
LAYER_RANK: dict[str, int] = {
    "collector.core": 0,
    "collector.observability": 0,
    "collector.signing": 1,
    "collector.identity": 1,
    "collector.governance": 1,
    "collector.storage": 1,
    "collector.business": 1,
    "collector.fetch": 2,
    "collector.engines": 3,
    "collector.orchestration": 4,
    "collector.app": 5,
    "demo": 6,
    "benchmarks": 6,
}


def _module_name(path: Path) -> str:
    relative = path.relative_to(ROOT).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _resolve(path: Path, node: ast.ImportFrom) -> str:
    module = _module_name(path)
    if node.level == 0:
        return node.module or ""
    if path.name == "__init__.py":
        package = module.split(".")
    else:
        package = module.split(".")[:-1]
    base = package[: len(package) - (node.level - 1)]
    if node.module:
        base = base + node.module.split(".")
    return ".".join(base)


def _rank(module: str) -> int | None:
    if module == "collector":
        return 0
    for prefix, rank in LAYER_RANK.items():
        if module == prefix or module.startswith(prefix + "."):
            return rank
    return None


class ArchitectureTests(unittest.TestCase):
    def test_imports_only_point_down_the_layer_stack(self) -> None:
        violations: list[str] = []
        modules_checked = 0

        for folder in ("collector", "demo", "benchmarks"):
            for path in sorted((ROOT / folder).rglob("*.py")):
                if "__pycache__" in path.parts:
                    continue
                module = _module_name(path)
                source_rank = _rank(module)
                if module.startswith("collector") and source_rank is None:
                    violations.append(f"{module}: not assigned to a layer")
                    continue
                assert source_rank is not None
                modules_checked += 1

                tree = ast.parse(path.read_text(encoding="utf-8"))
                for node in ast.walk(tree):
                    if isinstance(node, ast.ImportFrom):
                        target = _resolve(path, node)
                        if not target.startswith(
                            ("collector", "demo", "benchmarks")
                        ):
                            continue
                        target_rank = _rank(target)
                        if target_rank is None:
                            violations.append(
                                f"{module}: imports unassigned {target}"
                            )
                        elif target_rank > source_rank:
                            violations.append(
                                f"{module} (rank {source_rank}) imports "
                                f"{target} (rank {target_rank})"
                            )
                    elif isinstance(node, ast.Import):
                        for alias in node.names:
                            target = alias.name
                            if not target.startswith(
                                ("collector", "demo", "benchmarks")
                            ):
                                continue
                            target_rank = _rank(target)
                            if target_rank is None:
                                violations.append(
                                    f"{module}: imports unassigned {target}"
                                )
                            elif target_rank > source_rank:
                                violations.append(
                                    f"{module} (rank {source_rank}) imports "
                                    f"{target} (rank {target_rank})"
                                )

        self.assertGreater(modules_checked, 20)
        self.assertEqual(violations, [], "\n".join(violations))


if __name__ == "__main__":
    unittest.main()
