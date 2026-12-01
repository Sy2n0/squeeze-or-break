"""tokenjuice adapter: the hook written by `tokenjuice install claude-code` decides the command (fakes, no real tool)."""

import json
import subprocess
from pathlib import Path

import pytest

from squeeze_or_break.corpus import compressors as C
from squeeze_or_break.corpus.compressors import TokenjuiceCompressor

HOOK = "/usr/local/bin/tokenjuice claude-code-pre-tool-use --wrap-launcher /usr/local/bin/tokenjuice"


def _fake_install(hooks: list[dict], code: int = 0):
    def run(args, env=None, cwd=None):
        assert args == ["tokenjuice", "install", "claude-code"]
        d = Path(env["HOME"]) / ".claude"
        d.mkdir(parents=True, exist_ok=True)
        (d / "settings.json").write_text(json.dumps({"hooks": {"PreToolUse": hooks}}), encoding="utf-8")
        return subprocess.CompletedProcess(args, code, "", "boom" if code else "")
    return run


def _group(command: str, matcher: str = "Bash") -> dict:
    return {"matcher": matcher, "hooks": [{"type": "command", "command": command}]}


def test_hook_command_is_read_from_the_settings_the_install_wrote(tmp_path, monkeypatch):
    monkeypatch.setattr(C, "_run_text", _fake_install([_group("other-hook"), _group(HOOK)]))
    assert TokenjuiceCompressor.hook_command({"HOME": str(tmp_path)}) == HOOK


@pytest.mark.parametrize("hooks,code,msg", [([_group(HOOK)], 1, "install claude-code failed"),
                                            ([], 0, "found 0"),
                                            ([_group(HOOK, matcher="Read")], 0, "found 0"),
                                            ([_group(HOOK), _group(HOOK)], 0, "found 2")])
def test_failed_install_or_missing_hook_is_an_error_not_a_passthrough(tmp_path, monkeypatch, hooks, code, msg):
    monkeypatch.setattr(C, "_run_text", _fake_install(hooks, code))
    with pytest.raises(RuntimeError, match=msg):
        TokenjuiceCompressor.hook_command({"HOME": str(tmp_path)})


def _fake_hook(stdout: str, code: int = 0, seen: list | None = None):
    def run(args, input=None, env=None, **kw):
        if seen is not None:
            seen.append((args, json.loads(input)))
        return subprocess.CompletedProcess(args, code, stdout, "hook error" if code else "")
    return run


def test_wrap_runs_the_command_the_hook_returned(monkeypatch):
    seen: list = []
    new = "/usr/local/bin/tokenjuice wrap --keep-failures --source claude-code -- /usr/bin/bash -lc 'git log -n 3'"
    out = json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "updatedInput": {"command": new}}})
    monkeypatch.setattr(TokenjuiceCompressor, "hook_command", staticmethod(lambda env: HOOK))
    monkeypatch.setattr(subprocess, "run", _fake_hook(out, seen=seen))
    t = TokenjuiceCompressor()
    assert t.wrap(["git", "log", "-n", "3"], {"HOME": "/x"}) == ["sh", "-c", new]
    assert t.last_command == new
    args, payload = seen[0]
    assert args == ["sh", "-c", HOOK]
    assert payload["hook_event_name"] == "PreToolUse" and payload["tool_name"] == "Bash"
    assert payload["tool_input"] == {"command": "git log -n 3"}


def test_no_hook_output_is_a_passthrough_and_a_hook_failure_is_an_error(monkeypatch):
    monkeypatch.setattr(TokenjuiceCompressor, "hook_command", staticmethod(lambda env: HOOK))
    monkeypatch.setattr(subprocess, "run", _fake_hook(""))
    t = TokenjuiceCompressor()
    assert t.wrap(["npm", "ls", "--all"], {}) == ["npm", "ls", "--all"]
    assert t.last_command == "(passthrough) npm ls --all"
    monkeypatch.setattr(subprocess, "run", _fake_hook("", code=2))
    with pytest.raises(RuntimeError, match="hook failed"):
        t.wrap(["npm", "ls"], {})


def test_readme_context_claims_hold_for_the_corpus():
    """The README context says the pytest, tsc and eslint commands of the corpus exit non-zero (sample meta)."""
    import json as _json

    root = Path(__file__).resolve().parents[1]
    cats = set(TokenjuiceCompressor.context_categories)
    seen = set()
    for meta in sorted((root / "corpus" / "samples").glob("*/meta.json")):
        m = _json.loads(meta.read_text(encoding="utf-8"))
        if m["category"] in cats:
            seen.add(m["category"])
            assert m["exit_code"] != 0, m["sample_id"]
    assert seen == cats
    assert "--keep-failures" in TokenjuiceCompressor.readme_context
