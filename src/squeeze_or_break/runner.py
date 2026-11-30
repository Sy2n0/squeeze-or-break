"""Run loop: for each task x repeat, prepare the workdir -> adapter.setup -> agent.run -> check -> teardown."""

from __future__ import annotations

import json
import math
import os
import platform
import sys
import tempfile
import time
import traceback
import uuid
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .adapters import Adapter, get_adapter
from .agents import Agent, get_agent
from .config import RunConfig
from .meter import Meter, MeterServer, Tag, aggregate, load_price_table
from .meter.pricing import DEFAULT_INFERENCE_GEO, STANDARD_SPEED
from .results import RunMeta, RunResult, append_results, mask_secrets, write_meta, write_raw_log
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
    get_adapter(cfg.tool, cfg.tool_options)  # a wrong tool name is caught right away, even in a dry run
    agent = agent or get_agent(cfg.agent, cfg.agent_options)
    tasks = select_tasks(cfg)
    table = None
    if agent.uses_api:
        table = load_price_table(Path(cfg.pricing_file))
        if table.lookup(cfg.model) is None:
            # a model without a known price cannot keep to the budget, so the run does not start.
            raise ValueError(f"model {cfg.model!r} is not in {cfg.pricing_file}")
    est = sum(agent.estimate_cost_usd(t, cfg.model, table) for t in tasks) * cfg.repeats
    if math.isnan(est):
        raise ValueError(f"cannot estimate cost for model {cfg.model!r}")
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
    meter_server: MeterServer | None = None,
    remaining_budget_usd: float | None = None,
) -> RunResult:
    timestamp = _utcnow()
    passed = False
    error: str | None = None
    tokens: dict = dict(
        input_tokens=0,
        output_tokens=0,
        cache_read_tokens=0,
        cache_write_tokens=0,
        api_requests=0,
        cost_usd=0.0,
    )
    warnings: list[str] = []
    tag = Tag(run_id, task.id, repeat)
    log_parts: list[str] = []
    seed = cfg.seed + repeat
    wall = 0.0
    ar = None

    with tempfile.TemporaryDirectory(prefix=f"sob-{task.id}-", ignore_cleanup_errors=True) as tmp:
        workdir = Path(tmp)
        try:
            task.prepare(workdir)
            base_env = dict(os.environ)
            if meter_server is not None:
                # proxy adapters use this address as their upstream: agent -> compression proxy -> meter
                meter_server.set_tag(tag)
                base_env["ANTHROPIC_BASE_URL"] = meter_server.base_url(tag)
            env = adapter.setup(workdir, base_env)
            try:
                t0 = time.perf_counter()
                try:
                    ar = agent.run(
                        task,
                        workdir,
                        env,
                        cfg.model,
                        seed,
                        extra_allowed_tools=adapter.extra_allowed_tools(),
                        max_budget_usd=remaining_budget_usd if agent.uses_api else None,
                    )
                finally:
                    wall = time.perf_counter() - t0
                if meter_server is None:
                    tokens.update(
                        input_tokens=ar.input_tokens,
                        output_tokens=ar.output_tokens,
                        cache_read_tokens=ar.cache_read_tokens,
                        cost_usd=ar.cost_usd,
                    )
                log_parts.append(ar.log)
                error = ar.error
                warnings.extend(ar.warnings)
                if ar.raw:
                    agent_dir = raw_dir.parent / "agent"
                    agent_dir.mkdir(parents=True, exist_ok=True)
                    (agent_dir / f"{task.id}-r{repeat}.json").write_text(
                        mask_secrets(json.dumps(ar.raw, ensure_ascii=False, indent=2)),
                        encoding="utf-8",
                        newline="\n",
                    )
                ok, check_out = task.check(workdir)
                log_parts.append(f"[check] passed={ok}\n{check_out}")
                passed = ok and error is None
            finally:
                adapter.teardown()
        except Exception as e:  # one failure must not stop the whole run
            error = f"{type(e).__name__}: {e}"
            log_parts.append(traceback.format_exc())
        finally:
            if meter_server is not None:
                # tokens and cost come only from the meter's records, never from the agent's own report.
                if not meter_server.meter.wait_idle(30):
                    warnings.append("meter_not_idle")
                meter_server.set_tag(None)
                totals = aggregate(meter_server.meter.records_for(tag))
                tokens.update(
                    input_tokens=totals.input_tokens,
                    output_tokens=totals.output_tokens,
                    cache_read_tokens=totals.cache_read_tokens,
                    cache_write_tokens=totals.cache_write_tokens,
                    api_requests=totals.api_requests,
                    cost_usd=totals.cost_usd,
                )
                warnings.extend(totals.warnings)
                log_parts.append(f"[meter] {totals}")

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
        warnings=sorted(set(warnings)),
        num_turns=ar.num_turns if ar else None,
        terminal_reason=ar.terminal_reason if ar else None,
        permission_denials=ar.permission_denials if ar else 0,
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

    meter_server: MeterServer | None = None
    meter_meta: dict | None = None
    table = None
    if agent.uses_api:
        table = load_price_table(Path(cfg.pricing_file))
        meter_server = MeterServer(
            Meter(
                upstream=cfg.upstream_url,
                price_table=table,
                results_dir=out_dir,
                expected_model=cfg.model,  # one model per result
                # bodies go to a folder separate from public results (.gitignore: results/_bodies/)
                bodies_dir=out_dir / "_bodies" if cfg.save_bodies else None,
            )
        )
        meter_meta = {
            "upstream_url": cfg.upstream_url,
            "pricing_file": Path(cfg.pricing_file).as_posix(),
            "pricing_as_of": table.as_of,
            "pricing_source": table.source,
            "priced_speed": STANDARD_SPEED,
            "priced_inference_geo": DEFAULT_INFERENCE_GEO,
            "save_bodies": cfg.save_bodies,
            "expected_model": cfg.model,
        }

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
        meter=meter_meta,
        agent_info=agent.describe(),
        tool_info={"version": tool_version, "extra_allowed_tools": adapter.extra_allowed_tools()},
    )
    write_meta(meta_path, meta)

    summary = RunSummary(run_id=run_id, results=[], results_path=results_path, meta_path=meta_path)
    with meter_server if meter_server is not None else nullcontext():
        for repeat in range(cfg.repeats):
            for task in plan.tasks:
                est = agent.estimate_cost_usd(task, cfg.model, table if agent.uses_api else None)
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
                    meter_server=meter_server,
                    remaining_budget_usd=max(0.0, cfg.budget_usd - summary.spent_usd),
                )
                append_results(results_path, [r])  # finished runs survive even if the process dies midway
                summary.results.append(r)
                if r.cost_usd is None:
                    # without a known cost the budget cap cannot be kept, so stop.
                    summary.stopped_reason = (
                        f"cost unknown for {task.id} r{repeat} "
                        f"(warnings: {', '.join(r.warnings) or 'none'}); cannot enforce budget"
                    )
                    break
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
