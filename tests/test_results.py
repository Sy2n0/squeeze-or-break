import json

import pytest

from squeeze_or_break.results import (
    MASK,
    RunResult,
    append_results,
    load_results,
    mask_secrets,
    write_raw_log,
)

SCHEMA = [
    "run_id", "timestamp", "tool", "tool_version", "agent", "agent_version", "model",
    "suite", "task_id", "repeat", "passed", "input_tokens", "output_tokens",
    "cache_read_tokens", "cache_write_tokens", "api_requests", "cost_usd", "wall_time_s",
    "error", "warnings", "num_turns", "terminal_reason", "permission_denials",
]


def make(**kw):
    base = dict(
        run_id="r1", timestamp="2026-01-01T00:00:00+00:00", tool="baseline", tool_version="1",
        agent="fake", agent_version="1", model="m", suite="toy", task_id="t", repeat=0,
        passed=True,
    )
    base.update(kw)
    return RunResult(**base)


def test_schema_fields_match_spec():
    assert list(json.loads(make().to_json()).keys()) == SCHEMA


def test_jsonl_roundtrip(tmp_path):
    p = tmp_path / "out.jsonl"
    rows = [make(task_id="a", input_tokens=10), make(task_id="b", passed=False, error="boom")]
    append_results(p, rows[:1])
    append_results(p, rows[1:])
    assert len(p.read_text(encoding="utf-8").splitlines()) == 2
    assert load_results(p) == rows
    assert load_results(tmp_path) == rows


def test_from_dict_rejects_missing_required():
    d = json.loads(make().to_json())
    del d["task_id"]
    with pytest.raises(ValueError, match="task_id"):
        RunResult.from_dict(d)


def test_mask_secrets_env_and_patterns(tmp_path):
    env = {"ANTHROPIC_API_KEY": "my-secret-value-123"}
    text = "key=my-secret-value-123 other=sk-ant-api03-abcdefghijkl auth: Bearer abc.def.ghijkl"
    out = mask_secrets(text, env)
    assert "my-secret-value-123" not in out
    assert "sk-ant-api03" not in out
    assert "abc.def.ghijkl" not in out
    assert out.count(MASK) == 3

    log = tmp_path / "raw" / "x.log"
    write_raw_log(log, text, env)
    assert "my-secret-value-123" not in log.read_text(encoding="utf-8")
