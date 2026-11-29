"""가짜 에이전트. API를 호출하지 않는다.

태스크에 들어 있는 `solution/` 파일을 workdir에 덮어써서 "푼 척"한다.
토큰 수는 프롬프트·파일 크기로 만든 결정적인 가짜 값이다 (같은 seed면 같은 값).

options:
- sabotage (bool): True면 정답을 적용하지 않는다. 실패 경로 테스트용.
- cost_per_run (float): 실행 한 건당 가짜 비용. 예산 상한 테스트용.
- fail_with (str): 지정하면 예외를 던진다. 에러 경로 테스트용.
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
