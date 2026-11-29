import json

import pytest

from squeeze_or_break.config import load_config
from squeeze_or_break.results import load_results
from squeeze_or_break.runner import execute, make_plan


def cfg_for(tmp_path, **kw):
    base = dict(tool="baseline", agent="fake", suite="toy", repeats=2, output_dir=str(tmp_path))
    base.update(kw)
    return load_config(overrides=base)


def test_end_to_end_all_pass(tmp_path):
    s = execute(cfg_for(tmp_path), argv=["sob", "run"])
    assert len(s.results) == 6
    assert all(r.passed and r.error is None for r in s.results)
    assert {(r.task_id, r.repeat) for r in s.results} == {
        (t, rep) for t in ("add-function", "count-lines", "fix-typo") for rep in (0, 1)
    }
    assert len({r.run_id for r in s.results}) == 1
    assert all(r.input_tokens > 0 for r in s.results)

    assert load_results(s.results_path) == s.results

    meta = json.loads(s.meta_path.read_text(encoding="utf-8"))
    assert meta["run_id"] == s.run_id
    assert meta["seed"] == 0 and meta["tool"] == "baseline" and meta["model"] == "fake-model"
    assert meta["config"]["repeats"] == 2
    assert meta["finished_at"] and meta["stopped_reason"] is None
    assert meta["argv"] == ["sob", "run"]

    raws = sorted(p.name for p in (tmp_path / s.run_id / "raw").iterdir())
    assert len(raws) == 6 and "fix-typo-r0.log" in raws


def test_fake_tokens_are_deterministic_per_seed(tmp_path):
    a = execute(cfg_for(tmp_path / "a", repeats=1, seed=3))
    b = execute(cfg_for(tmp_path / "b", repeats=1, seed=3))
    key = lambda s: [(r.task_id, r.input_tokens, r.output_tokens) for r in s.results]
    assert key(a) == key(b)


def test_sabotage_fails_checks(tmp_path):
    s = execute(cfg_for(tmp_path, repeats=1, agent_options={"sabotage": True}))
    assert len(s.results) == 3
    assert not any(r.passed for r in s.results)
    assert all(r.error is None for r in s.results)


def test_agent_exception_is_recorded_not_raised(tmp_path):
    s = execute(cfg_for(tmp_path, repeats=1, agent_options={"fail_with": "kaboom"}))
    assert len(s.results) == 3
    assert all(not r.passed and "kaboom" in r.error for r in s.results)


def test_budget_cap_stops_run(tmp_path):
    cfg = cfg_for(tmp_path, repeats=1, budget_usd=2.5, agent_options={"cost_per_run": 1.0})
    assert make_plan(cfg).estimated_cost_usd == pytest.approx(3.0)
    s = execute(cfg)
    assert len(s.results) == 2
    assert s.spent_usd == pytest.approx(2.0)
    assert s.stopped_reason and "budget" in s.stopped_reason
    assert len(s.skipped) == 1
    meta = json.loads(s.meta_path.read_text(encoding="utf-8"))
    assert "budget" in meta["stopped_reason"]


def test_task_filter(tmp_path):
    s = execute(cfg_for(tmp_path, repeats=1, tasks=["fix-typo"]))
    assert [r.task_id for r in s.results] == ["fix-typo"]
    with pytest.raises(ValueError, match="unknown task ids"):
        make_plan(cfg_for(tmp_path, tasks=["nope"]))
