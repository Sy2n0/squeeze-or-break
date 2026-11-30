"""Fake agent. Never calls an API.

It "solves" a task by copying the task's `solution/` files over the workdir.
Token counts are deterministic fake values derived from prompt and file sizes (same seed, same values).

options:
- sabotage (bool): if True, the solution is not applied. For testing the failure path.
- cost_per_run (float): fake cost per run. For testing the budget cap.
- fail_with (str): if set, raise an exception. For testing the error path.
"""

from __future__ import annotations

import random
import shutil
from pathlib import Path

from .. import __version__
from .base import Agent, AgentRun


def _approx_tokens(n_chars: int) -> int:
    return max(1, n_chars // 4)


class FakeAgent(Agent):
    name = "fake"

    def version(self) -> str:
        return f"builtin-{__version__}"

    def estimate_cost_usd(self, task, model: str, price_table=None) -> float:
        return float(self.options.get("cost_per_run", 0.0))

    def run(self, task, workdir: Path, env: dict[str, str], model: str, seed: int,
            *, extra_allowed_tools=(), max_budget_usd=None) -> AgentRun:
        if self.options.get("fail_with"):
            raise RuntimeError(str(self.options["fail_with"]))

        rng = random.Random(f"{seed}:{task.id}")
        context_chars = len(task.prompt) + sum(
            len(p.read_text(encoding="utf-8")) for p in sorted(workdir.rglob("*")) if p.is_file()
        )

        applied: list[str] = []
        if not self.options.get("sabotage", False) and task.solution_dir is not None:
            for src in sorted(task.solution_dir.rglob("*")):
                if src.is_file():
                    rel = src.relative_to(task.solution_dir)
                    dst = workdir / rel
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(src, dst)
                    applied.append(rel.as_posix())
        solution_chars = sum(len((workdir / a).read_text(encoding="utf-8")) for a in applied)

        log = f"[fake-agent] task={task.id} model={model} applied={applied}\n"
        return AgentRun(
            input_tokens=_approx_tokens(context_chars) + rng.randint(0, 20),
            output_tokens=_approx_tokens(solution_chars) + rng.randint(0, 5),
            cache_read_tokens=0,
            cost_usd=float(self.options.get("cost_per_run", 0.0)),
            log=log,
        )
