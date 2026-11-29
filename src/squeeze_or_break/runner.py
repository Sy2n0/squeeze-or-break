"""실행 루프: 태스크 × repeats 마다 workdir 준비 → adapter.setup → agent.run → check → teardown."""

from __future__ import annotations

import os
import platform
import sys
import tempfile
import time
import traceback
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .adapters import Adapter, get_adapter
from .agents import Agent, get_agent
from .config import RunConfig
from .results import RunMeta, RunResult, append_results, write_meta, write_raw_log
from .suites import Task, load_suite


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class RunPlan:
    config: RunConfig
    tasks: list[Task]
    estimated_cost_usd: float

    @property
    def n_runs(self) -> int:
        return len(self.tasks) * self.config.repeats

    def describe(self) -> str:
        c = self.config
        return "\n".join(
            [
                f"tool={c.tool} agent={c.agent} model={c.model} suite={c.suite}",
                f"tasks={len(self.tasks)} repeats={c.repeats} runs={self.n_runs} seed={c.seed}",
                f"estimated cost: ${self.estimated_cost_usd:.4f} (budget cap: ${c.budget_usd:.2f})",
                "tasks: " + ", ".join(t.id for t in self.tasks),
            ]
        )


@dataclass
class RunSummary:
    run_id: str
    results: list[RunResult]
    results_path: Path
    meta_path: Path
    stopped_reason: str | None = None
    spent_usd: float = 0.0
    skipped: list[tuple[str, int]] = field(default_factory=list)


def select_tasks(cfg: RunConfig) -> list[Task]:
    tasks = load_suite(cfg.suite)
    if cfg.tasks:
        wanted = set(cfg.tasks)
        unknown = wanted - {t.id for t in tasks}
        if unknown:
            raise ValueError(f"unknown task ids in suite {cfg.suite!r}: {sorted(unknown)}")
        tasks = [t for t in tasks if t.id in wanted]
    return tasks


def make_plan(cfg: RunConfig, agent: Agent | None = None) -> RunPlan:
    get_adapter(cfg.tool, cfg.tool_options)  # 잘못된 도구 이름은 dry-run에서도 바로 잡는다
    agent = agent or get_agent(cfg.agent, cfg.agent_options)
    tasks = select_tasks(cfg)
    est = sum(agent.estimate_cost_usd(t, cfg.model) for t in tasks) * cfg.repeats
    return RunPlan(config=cfg, tasks=tasks, estimated_cost_usd=est)


def new_run_id(tool: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{tool}-{uuid.uuid4().hex[:6]}"


def run_one(
    *,
    run_id: str,
    cfg: RunConfig,
    task: Task,
    repeat: int,
    adapter: Adapter,
    agent: Agent,
    tool_version: str,
    agent_version: str,
    raw_dir: Path,
) -> RunResult:
    timestamp = _utcnow()
    passed = False
    error: str | None = None
    tokens = dict(input_tokens=0, output_tokens=0, cache_read_tokens=0, cost_usd=0.0)
    log_parts: list[str] = []
    seed = cfg.seed + repeat
    wall = 0.0

    with tempfile.TemporaryDirectory(prefix=f"sob-{task.id}-", ignore_cleanup_errors=True) as tmp:
        workdir = Path(tmp)
        try:
            task.prepare(workdir)
            env = adapter.setup(workdir, dict(os.environ))
            try:
                t0 = time.perf_counter()
                try:
                    ar = agent.run(task, workdir, env, cfg.model, seed)
                finally:
                    wall = time.perf_counter() - t0
                tokens = dict(
                    input_tokens=ar.input_tokens,
                    output_tokens=ar.output_tokens,
                    cache_read_tokens=ar.cache_read_tokens,
                    cost_usd=ar.cost_usd,
                )
                log_parts.append(ar.log)
                error = ar.error
                ok, check_out = task.check(workdir)
                log_parts.append(f"[check] passed={ok}\n{check_out}")
                passed = ok and error is None
            finally:
                adapter.teardown()
        except Exception as e:  # 한 건 실패가 전체 실행을 멈추지 않게 한다
            error = f"{type(e).__name__}: {e}"
            log_parts.append(traceback.format_exc())

    write_raw_log(raw_dir / f"{task.id}-r{repeat}.log", "\n".join(log_parts))
    return RunResult(
        run_id=run_id,
        timestamp=timestamp,
        tool=cfg.tool,
        tool_version=tool_version,
        agent=cfg.agent,
        agent_version=agent_version,
        model=cfg.model,
        suite=cfg.suite,
        task_id=task.id,
        repeat=repeat,
        passed=passed,
        wall_time_s=round(wall, 4),
        error=error,
        **tokens,
    )


def execute(
    cfg: RunConfig,
    *,
    config_path: Path | None = None,
    argv: list[str] | None = None,
    adapter: Adapter | None = None,
    agent: Agent | None = None,
) -> RunSummary:
    adapter = adapter or get_adapter(cfg.tool, cfg.tool_options)
    agent = agent or get_agent(cfg.agent, cfg.agent_options)
    plan = make_plan(cfg, agent)

    adapter.install()
    tool_version = adapter.version()
    agent_version = agent.version()

    run_id = new_run_id(cfg.tool)
    out_dir = Path(cfg.output_dir)
    results_path = out_dir / f"{run_id}.jsonl"
    meta_path = out_dir / f"{run_id}.meta.json"
    raw_dir = out_dir / run_id / "raw"

    meta = RunMeta(
        run_id=run_id,
        sob_version=__version__,
        started_at=_utcnow(),
        finished_at=None,
        config_path=Path(config_path).as_posix() if config_path else None,
        config=cfg.to_dict(),
        seed=cfg.seed,
        tool=cfg.tool,
        tool_version=tool_version,
        agent=cfg.agent,
        agent_version=agent_version,
        model=cfg.model,
        suite=cfg.suite,
        python_version=sys.version.split()[0],
        platform=platform.platform(),
        argv=list(argv or []),
    )
    write_meta(meta_path, meta)

    summary = RunSummary(run_id=run_id, results=[], results_path=results_path, meta_path=meta_path)
    for repeat in range(cfg.repeats):
        for task in plan.tasks:
            est = agent.estimate_cost_usd(task, cfg.model)
            if summary.spent_usd + est > cfg.budget_usd:
                summary.stopped_reason = (
                    f"budget cap ${cfg.budget_usd:.2f} reached "
                    f"(spent ${summary.spent_usd:.4f}, next run est ${est:.4f})"
                )
                break
            r = run_one(
                run_id=run_id,
                cfg=cfg,
                task=task,
                repeat=repeat,
                adapter=adapter,
                agent=agent,
                tool_version=tool_version,
                agent_version=agent_version,
                raw_dir=raw_dir,
            )
            append_results(results_path, [r])  # 중간에 죽어도 끝난 건은 남는다
            summary.results.append(r)
            summary.spent_usd += r.cost_usd
        if summary.stopped_reason:
            break

    if summary.stopped_reason:
        done = {(r.task_id, r.repeat) for r in summary.results}
        summary.skipped = [
            (t.id, rep) for rep in range(cfg.repeats) for t in plan.tasks if (t.id, rep) not in done
        ]

    meta.finished_at = _utcnow()
    meta.stopped_reason = summary.stopped_reason
    write_meta(meta_path, meta)
    return summary
