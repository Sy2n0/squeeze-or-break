"""Runner + meter end to end: tokens and cost come from the meter's records, not the agent's own report."""

import json
import shutil
import urllib.request
from pathlib import Path

import pytest

from fakes import ScriptedResponse, FakeUpstream, streaming_events
from squeeze_or_break.agents.base import Agent, AgentRun
from squeeze_or_break.config import load_config
from squeeze_or_break.runner import execute

ROOT = Path(__file__).resolve().parents[1]
FAKE_KEY = "sk-ant-api03-RUNNER_FAKE_KEY_0123456789"


class FakeHttpAgent(Agent):
    """Calls the API twice through the meter and applies the solution. The self-reported tokens are deliberately wrong."""

    name = "fake-http"
    uses_api = True

    def version(self):
        return "test"

    def run(self, task, workdir, env, model, seed, **kw):
        base = env["ANTHROPIC_BASE_URL"]
        for _ in range(2):
            req = urllib.request.Request(
                base + "/v1/messages",
                data=json.dumps({"model": model, "max_tokens": 10, "stream": True,
                                 "messages": [{"role": "user", "content": task.prompt}]}).encode(),
                headers={"x-api-key": env.get("ANTHROPIC_API_KEY", ""),
                         "anthropic-version": "2023-06-01", "content-type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                resp.read()
        if self.options.get("solve", True):
            shutil.copytree(task.solution_dir, workdir, dirs_exist_ok=True)
        return AgentRun(input_tokens=999_999, output_tokens=999_999, cost_usd=999.0)


def handler(model="claude-opus-5-5"):
    def h(req):
        return ScriptedResponse(headers=[("Content-Type", "text/event-stream")],
                                chunks=[streaming_events(model=model)])
    return h


def cfg(tmp_path, upstream, **kw):
    base = dict(tool="baseline", agent="fake", suite="toy", repeats=1, model="claude-opus-5-5",
                output_dir=str(tmp_path / "results"), upstream_url=upstream,
                pricing_file=str(ROOT / "configs" / "pricing" / "anthropic.yaml"))
    base.update(kw)
    return load_config(overrides=base)


def test_runner_uses_meter_numbers_not_agent_self_report(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    with FakeUpstream(handler()) as up:
        s = execute(cfg(tmp_path, up.url), agent=FakeHttpAgent())
    assert len(s.results) == 3 and all(r.passed for r in s.results)
    one = (25 * 4.00 + 1000 * 5.00 + 5000 * 0.20 + 15 * 20.00) / 1e6
    for r in s.results:
        assert r.api_requests == 2
        assert (r.input_tokens, r.output_tokens) == (50, 30)
        assert (r.cache_write_tokens, r.cache_read_tokens) == (2000, 10000)
        assert r.cost_usd == pytest.approx(2 * one)
        assert r.warnings == []
    # the upstream got the original path without the tag
    assert {q.target for q in up.received} == {"/v1/messages"}
    assert all(q.header("x-api-key") == FAKE_KEY for q in up.received)

    meta = json.loads(s.meta_path.read_text(encoding="utf-8"))
    assert meta["meter"]["pricing_as_of"] == "2026-11-29"
    assert meta["meter"]["priced_speed"] == "standard"
    assert meta["meter"]["priced_inference_geo"] == "global"

    # no key on the public results side (excluding the bodies folder)
    out = tmp_path / "results"
    for p in out.rglob("*"):
        if p.is_file() and "_bodies" not in p.parts:
            assert FAKE_KEY not in p.read_text(encoding="utf-8", errors="replace"), p
    assert (out / s.run_id / "meter.jsonl").is_file()
    assert any((out / "_bodies" / s.run_id).iterdir())


def test_unpriced_configured_model_refused_before_start(tmp_path):
    with FakeUpstream(handler()) as up:
        with pytest.raises(ValueError, match="not in"):
            execute(cfg(tmp_path, up.url, model="claude-imaginary-9"), agent=FakeHttpAgent())
        assert up.received == []  # not a single request went out


def test_response_model_mismatch_and_unpriced_stops_run(tmp_path):
    # the config says opus-5-5 but the upstream answered with another model (not in the price table)
    with FakeUpstream(handler(model="claude-imaginary-9")) as up:
        s = execute(cfg(tmp_path, up.url), agent=FakeHttpAgent())
    assert len(s.results) == 1
    r = s.results[0]
    assert r.cost_usd is None
    assert "unpriced_model:claude-imaginary-9" in r.warnings
    assert "model_mismatch:claude-imaginary-9" in r.warnings
    assert "cost unknown" in s.stopped_reason
