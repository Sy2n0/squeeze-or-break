"""Tests for the Claude Code agent. No real API is called.

- unit: environment (isolation, auth, model pinning), command line, parsing of the result JSON
- integration: the pinned binary (.sob/tools) runs end to end against a fake model upstream + the meter.
  Skipped when the binary is missing (`sob install claude-code`).
"""

import json
import os
import threading
from pathlib import Path

import pytest

from fake_model import FakeModel, result_text, tool_results
from fakes import FakeUpstream
from squeeze_or_break.agents.claude_code import ClaudeCodeAgent, binary_path, find_managed_policy
from squeeze_or_break.config import load_config
from squeeze_or_break.runner import execute, make_plan
from squeeze_or_break.suites import load_suite

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "configs" / "agents" / "claude-code.yaml"
FAKE_KEY = "sk-ant-api03-CC_TEST_FAKE_KEY_0123456789abcdef"
TASKS = {t.id: t for t in load_suite("small")}


def make_agent(**opts):
    return ClaudeCodeAgent({"config": str(CONFIG), "tools_root": str(ROOT / ".sob/tools/claude-code"),
                            **opts})


# --- unit -----------------------------------------------------------------------


def test_env_is_isolated_and_minimal(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    for k, v in {"CLAUDE_CODE_ENTRYPOINT": "claude-vscode", "CLAUDE_CODE_SESSION_ID": "leak",
                 "ANTHROPIC_AUTH_TOKEN": "oauth-leak", "CLAUDE_CODE_OAUTH_TOKEN": "oauth-leak2",
                 "CLAUDE_EFFORT": "max", "MY_RANDOM_VAR": "x", "CLAUDE_CONFIG_DIR": "C:/real/.claude"}.items():
        monkeypatch.setenv(k, v)
    parent = dict(os.environ, ANTHROPIC_BASE_URL="http://127.0.0.1:1/_sob/r/t/0",
                  RTK_EXAMPLE_VAR="added-by-adapter", ANTHROPIC_AUTH_TOKEN="adapter-cannot-add")
    env = make_agent().build_env(parent, tmp_path, "claude-haiku-5-5")

    for leaked in ("CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "ANTHROPIC_AUTH_TOKEN",
                   "CLAUDE_CODE_OAUTH_TOKEN", "CLAUDE_EFFORT", "MY_RANDOM_VAR"):
        assert leaked not in env, leaked
    assert env["RTK_EXAMPLE_VAR"] == "added-by-adapter"  # values added by the adapter are passed
    assert env["ANTHROPIC_API_KEY"] == FAKE_KEY
    assert env["ANTHROPIC_BASE_URL"].endswith("/_sob/r/t/0")
    for k in ("HOME", "USERPROFILE"):
        assert env[k] == str(tmp_path)
    assert env["CLAUDE_CONFIG_DIR"] == str(tmp_path / ".claude")
    assert env["CLAUDE_CODE_DISABLE_FAST_MODE"] == "1"
    for k in ("ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
              "ANTHROPIC_DEFAULT_OPUS_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL"):
        assert env[k] == "claude-haiku-5-5"


def test_env_requires_api_key_and_meter(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="ANTHROPIC_API_KEY"):
        make_agent().build_env({"ANTHROPIC_BASE_URL": "http://x"}, tmp_path, "m")
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    with pytest.raises(RuntimeError, match="meter"):
        make_agent().build_env(dict(os.environ), tmp_path, "m")


def test_command_flags():
    a = make_agent()
    cmd = a.build_command(TASKS["fix-failing-test"], "claude-haiku-5-5", ["Bash(rtk *)"], 0.25)
    joined = " ".join(cmd)
    assert cmd[1:3] == ["-p", TASKS["fix-failing-test"].prompt]
    assert "--max-turns 20" in joined  # per-task max_turns
    assert "--bare" not in cmd and "--dangerously-skip-permissions" not in cmd
    assert "--permission-mode acceptEdits" in joined
    assert "--permission-prompts none" in joined and "--strict-mcp-config" in cmd
    assert "--no-session-persistence" in cmd and "--max-budget-usd 0.2500" in joined
    allowed = cmd[cmd.index("--allowedTools") + 1: cmd.index("--disallowedTools")]
    assert "Bash(git diff *)" in allowed and "Bash(rtk *)" in allowed
    denied = cmd[cmd.index("--disallowedTools") + 1:]
    assert "Bash(rm *)" in denied and "Bash(curl *)" in denied
    assert json.loads(cmd[cmd.index("--settings") + 1])["fastMode"] is False


def test_same_allowlist_for_every_tool():
    a = make_agent()
    base = a.build_command(TASKS["fix-typo"], "m", [], None)
    with_tool = a.build_command(TASKS["fix-typo"], "m", ["Bash(rtk *)"], None)
    assert [x for x in with_tool if x != "Bash(rtk *)"] == base


def test_parse_result_json():
    a = make_agent()
    res = {"type": "result", "subtype": "error_max_turns", "terminal_reason": "max_turns",
           "is_error": True, "num_turns": 6, "total_cost_usd": 0.01, "fast_mode_state": "off",
           "permission_denials": [{"tool_name": "Bash"}, {"tool_name": "Bash"}]}
    ar = a._parse(json.dumps(res).encode(), b"", 1, False, ["claude", "-p", "secret prompt"])
    assert (ar.terminal_reason, ar.num_turns, ar.permission_denials) == ("max_turns", 6, 2)
    assert ar.warnings == [] and ar.error is None
    assert "secret prompt" not in ar.log

    fast = dict(res, fast_mode_state="on", terminal_reason="completed", is_error=False)
    assert "fast_mode_state:on" in a._parse(json.dumps(fast).encode(), b"", 0, False, ["c"]).warnings

    t = a._parse(b"", b"", None, True, ["c"])
    assert (t.terminal_reason, t.error) == ("sob_timeout", "agent_timeout")


def test_plan_estimate_uses_price_table_and_task_turns():
    cfg = load_config(overrides=dict(agent="claude-code", agent_options={"config": str(CONFIG)},
                                     model="claude-haiku-5-5", suite="small", tasks=["fix-typo"],
                                     pricing_file=str(ROOT / "configs/pricing/anthropic.yaml")))
    plan = make_plan(cfg, agent=make_agent())
    # 6 turns x (40,000 x $0.125 + 2,000 x $0.50) / 1M
    assert plan.estimated_cost_usd == pytest.approx(6 * (40_000 * 0.125 + 2_000 * 0.50) / 1e6)


def test_no_managed_policy_on_this_machine():
    assert find_managed_policy() == []


# --- integration: real binary + fake model ----------------------------------------------

BINARY = binary_path("2.1.326", ROOT / ".sob/tools/claude-code")
needs_binary = pytest.mark.skipif(not BINARY.is_file(), reason="run `sob install claude-code`")


def run_cc(tmp_path, model: FakeModel, task="fix-typo", budget=1.0):
    with FakeUpstream(model) as up:
        cfg = load_config(overrides=dict(
            agent="claude-code", model="claude-haiku-5-5", suite="small", tasks=[task], repeats=1,
            budget_usd=budget, output_dir=str(tmp_path / "results"), upstream_url=up.url,
            pricing_file=str(ROOT / "configs/pricing/anthropic.yaml")))
        s = execute(cfg, agent=make_agent())
    return s, up


@pytest.fixture
def personal_setup(tmp_path, monkeypatch):
    """Simulate 'personal settings': a canary CLAUDE.md, a hook, session variables. With isolation none of them may be visible."""
    home = tmp_path / "personal-home"
    cfgdir = home / ".claude"
    cfgdir.mkdir(parents=True)
    (cfgdir / "CLAUDE.md").write_text("CANARY_PERSONAL_CLAUDE_MD_7f3a", encoding="utf-8")
    marker = tmp_path / "hook-ran.txt"
    hook = {"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command",
            "command": f"python -c \"open(r'{marker}','w').write('x')\""}]}]}}
    (cfgdir / "settings.json").write_text(json.dumps(hook), encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfgdir))
    monkeypatch.setenv("CLAUDE_CODE_ENTRYPOINT", "CANARY_ENTRYPOINT")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "CANARY_AUTH_TOKEN")
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    return marker


@needs_binary
def test_isolated_run_allows_reads_denies_rm_and_passes(tmp_path, personal_setup):
    fix = "python -c \"open('greeting.txt','w').write('Hello, world!\\n')\""
    model = FakeModel([
        ("Bash", {"command": "ls", "description": "list"}),
        ("Bash", {"command": "rm greeting.txt", "description": "delete"}),
        ("Bash", {"command": "curl https://example.com", "description": "net"}),
        ("Bash", {"command": "git status", "description": "status"}),
        ("Bash", {"command": fix, "description": "fix"}),
        ("text", "done"),
    ])
    s, up = run_cc(tmp_path, model)
    r = s.results[0]

    assert r.passed, (r.error, r.warnings)
    assert r.permission_denials == 2  # rm, curl
    assert r.terminal_reason is not None
    assert r.api_requests >= 6 and r.cost_usd is not None and r.cost_usd > 0
    assert "fast_mode_state:on" not in r.warnings
    assert not any(w.startswith("model_mismatch") for w in r.warnings)

    # the allowed ls and git status really ran and their output went back to the model
    reqs = model.agent_requests
    assert "greeting.txt" in result_text(tool_results(reqs[1])[0])
    assert "On branch main" in result_text(tool_results(reqs[4])[0])

    # isolation: the personal CLAUDE.md, hook, session variables and AUTH_TOKEN appear nowhere
    assert not personal_setup.exists(), "personal hook ran"
    for q in up.received:
        blob = q.body.decode("utf-8", "replace") + json.dumps(q.headers)
        assert "CANARY_PERSONAL_CLAUDE_MD_7f3a" not in blob
        assert "CANARY_ENTRYPOINT" not in blob and "claude-vscode" not in blob
        assert "CANARY_AUTH_TOKEN" not in blob
        assert q.header("x-api-key") == FAKE_KEY
        assert q.header("authorization") is None

    meta = json.loads(s.meta_path.read_text(encoding="utf-8"))
    assert meta["agent_info"]["version"] == "2.1.326"
    assert len(meta["agent_info"]["binary_sha256"]) == 64
    assert meta["agent_info"]["managed_policy"] == []
    assert meta["tool_info"]["extra_allowed_tools"] == []
    agent_json = json.loads((tmp_path / "results" / s.run_id / "agent" / "fix-typo-r0.json")
                            .read_text(encoding="utf-8"))
    assert agent_json["fast_mode_state"] == "off"


@needs_binary
def test_turn_limit_is_recorded_as_terminal_reason(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    model = FakeModel([("Bash", {"command": "ls", "description": "list"})], loop_last=True)
    s, _ = run_cc(tmp_path, model)  # fix-typo: max_turns 6
    r = s.results[0]
    assert not r.passed
    assert r.terminal_reason == "max_turns"
    assert r.num_turns is not None and r.num_turns >= 6


@needs_binary
def test_agent_timeout_kills_process(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    stall = threading.Event()
    model = FakeModel([("text", "never finishes")], stall=stall)
    agent = make_agent()
    task = TASKS["fix-typo"]
    object.__setattr__(task, "agent_timeout_s", 8.0)
    try:
        with FakeUpstream(model) as up:
            cfg = load_config(overrides=dict(
                agent="claude-code", model="claude-haiku-5-5", suite="small", tasks=["fix-typo"],
                output_dir=str(tmp_path / "results"), upstream_url=up.url,
                pricing_file=str(ROOT / "configs/pricing/anthropic.yaml")))
            import squeeze_or_break.runner as runner_mod

            monkeypatch.setattr(runner_mod, "select_tasks", lambda c: [task])
            s = execute(cfg, agent=agent)
            stall.set()
    finally:
        object.__setattr__(task, "agent_timeout_s", 300.0)
    r = s.results[0]
    assert r.terminal_reason == "sob_timeout" and r.error == "agent_timeout"
    assert r.wall_time_s < 60
