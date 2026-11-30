"""Runner for Claude Code headless (`claude -p`).

Isolation (https://code.claude.com/docs/en/env-vars, /settings)
- Every run uses a new temporary folder as HOME / USERPROFILE / CLAUDE_CONFIG_DIR / APPDATA / LOCALAPPDATA.
  Personal ~/.claude settings, hooks, MCP, CLAUDE.md and session history are not visible.
- The environment does not inherit the parent's; it is built from an OS allowlist plus values we set.
  (So the parent's CLAUDE_* session variables, ANTHROPIC_AUTH_TOKEN and OAuth tokens never leak in.)
- If managed settings (admin policy) exist, the run is refused.

Auth: ANTHROPIC_API_KEY only. (In -p mode the key is always used when present. AUTH_TOKEN takes priority over the key, so it is never passed.)
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml

from ..results import mask_secrets
from .base import Agent, AgentRun

DEFAULT_CONFIG = "configs/agents/claude-code.yaml"
TOOLS_ROOT = Path(".sob") / "tools" / "claude-code"

# Only OS-essential variables are taken from the parent environment. Everything else is dropped.
OS_ENV_ALLOWLIST = (
    "PATH", "PATHEXT", "SYSTEMROOT", "SystemRoot", "SYSTEMDRIVE", "SystemDrive", "WINDIR",
    "COMSPEC", "ComSpec", "OS", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
    "PROCESSOR_IDENTIFIER", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData",
    "CommonProgramFiles", "CommonProgramFiles(x86)", "CommonProgramW6432",
    "LANG", "LC_ALL", "LC_CTYPE", "TERM", "TZ",
)
# Variables never passed even if an adapter put them in env (auth bypass, breaking isolation)
NEVER_FORWARD = (
    "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_PROFILE",
    "CLAUDE_CONFIG_DIR", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA",
)

MANAGED_SETTINGS_PATHS = {
    "Windows": [Path(r"C:\Program Files\ClaudeCode\managed-settings.json"),
                Path(r"C:\Program Files\ClaudeCode\managed-settings.d")],
    "Darwin": [Path("/Library/Application Support/ClaudeCode/managed-settings.json"),
               Path("/Library/Application Support/ClaudeCode/managed-settings.d")],
    "Linux": [Path("/etc/claude-code/managed-settings.json"),
              Path("/etc/claude-code/managed-settings.d")],
}


def find_managed_policy() -> list[str]:
    """Return the location of Claude Code managed settings if any (they would break isolation)."""
    found = [str(p) for p in MANAGED_SETTINGS_PATHS.get(platform.system(), []) if p.exists()]
    if platform.system() == "Windows":
        import winreg

        for hive, name in ((winreg.HKEY_LOCAL_MACHINE, "HKLM"), (winreg.HKEY_CURRENT_USER, "HKCU")):
            try:
                with winreg.OpenKey(hive, r"SOFTWARE\Policies\ClaudeCode"):
                    found.append(rf"{name}\SOFTWARE\Policies\ClaudeCode")
            except OSError:
                pass
    return found


def binary_path(version: str, root: Path = TOOLS_ROOT) -> Path:
    exe = "claude.exe" if platform.system() == "Windows" else "claude"
    return root / version / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / exe


def install(version: str, root: Path = TOOLS_ROOT) -> Path:
    """Install the official npm package at the pinned version inside the project (https://code.claude.com/docs/en/setup)."""
    npm = shutil.which("npm")
    if npm is None:
        raise RuntimeError("npm not found (Node.js 22+ required for the npm package)")
    prefix = root / version
    prefix.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [npm, "install", "--prefix", str(prefix), "--no-audit", "--no-fund", "--no-save",
         f"@anthropic-ai/claude-code@{version}"],
        check=True,
    )
    return binary_path(version, root)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def load_agent_config(path: str | Path) -> dict[str, Any]:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    for k in ("version", "tools", "permission_mode", "allowed_tools", "disallowed_tools"):
        if k not in data:
            raise ValueError(f"{path}: missing {k!r}")
    return data


def _kill_tree(proc: subprocess.Popen) -> None:
    if platform.system() == "Windows":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                       capture_output=True, check=False)
    else:
        try:
            os.killpg(proc.pid, 9)
        except OSError:
            proc.kill()


class ClaudeCodeAgent(Agent):
    name = "claude-code"
    uses_api = True

    def __init__(self, options: dict[str, Any] | None = None) -> None:
        super().__init__(options)
        self.config_path = Path(self.options.get("config", DEFAULT_CONFIG))
        self.config = load_agent_config(self.config_path)
        self.tools_root = Path(self.options.get("tools_root", TOOLS_ROOT))
        self.binary = Path(self.options.get("binary") or binary_path(self.config["version"], self.tools_root))
        self._version_checked: str | None = None

    # --- version -----------------------------------------------------------------

    def version(self) -> str:
        if self._version_checked is None:
            if not self.binary.is_file():
                raise RuntimeError(
                    f"Claude Code {self.config['version']} not installed at {self.binary}. "
                    "Run: sob install claude-code"
                )
            out = subprocess.run([str(self.binary), "--version"], capture_output=True, text=True,
                                 timeout=60, env=self._base_env(Path(tempfile.gettempdir())))
            got = out.stdout.strip().split(" ", 1)[0]
            if got != self.config["version"]:
                raise RuntimeError(f"Claude Code version mismatch: want {self.config['version']}, got {got!r}")
            self._version_checked = got
        return self._version_checked

    def describe(self) -> dict[str, Any]:
        """Reproducibility info for meta."""
        return {
            "version": self.version(),
            "binary_sha256": sha256_file(self.binary),
            "config_path": self.config_path.as_posix(),
            "config": self.config,
            "managed_policy": find_managed_policy(),
        }

    # --- cost estimate (upper bound checked before running) ------------------------

    def max_turns_for(self, task) -> int:
        return int(task.max_turns or self.config.get("default_max_turns", 10))

    def timeout_for(self, task) -> float:
        return float(task.agent_timeout_s or self.config.get("default_agent_timeout_s", 600))

    def estimate_cost_usd(self, task, model: str, price_table=None) -> float:
        if price_table is None:
            return 0.0
        mp = price_table.lookup(model)
        if mp is None:
            return float("nan")
        est = self.config.get("estimate", {})
        prompt = int(est.get("prompt_tokens_per_turn", 40000))
        out = int(est.get("output_tokens_per_turn", 2000))
        p = mp.price_for(prompt)
        per_turn = (prompt * p.cache_write_5m + out * p.output) / 1_000_000
        return per_turn * self.max_turns_for(task)

    # --- run ---------------------------------------------------------------------

    def _base_env(self, home: Path) -> dict[str, str]:
        env = {k: os.environ[k] for k in OS_ENV_ALLOWLIST if k in os.environ}
        # Put it first so python/pytest used by the task always point to this benchmark's venv
        env["PATH"] = os.pathsep.join(
            [str(Path(sys.executable).parent), env.get("PATH", "")]
        )
        for k in ("HOME", "USERPROFILE"):
            env[k] = str(home)
        env["APPDATA"] = str(home / "AppData" / "Roaming")
        env["LOCALAPPDATA"] = str(home / "AppData" / "Local")
        env["CLAUDE_CONFIG_DIR"] = str(home / ".claude")
        tmp = home / "tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        env["TEMP"] = env["TMP"] = env["TMPDIR"] = str(tmp)
        return env

    def build_env(self, parent_env: dict[str, str], home: Path, model: str) -> dict[str, str]:
        env = self._base_env(home)
        # Pass only variables the runner/adapter changed or added (values inherited from the parent shell are dropped).
        for k, v in parent_env.items():
            if k in NEVER_FORWARD or k in env:
                continue
            if os.environ.get(k) != v:
                env[k] = v
        if parent_env.get("PATH") and parent_env.get("PATH") != os.environ.get("PATH"):
            env["PATH"] = parent_env["PATH"]  # when the adapter put a wrapper command's location on PATH
        key = parent_env.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_API_KEY")
        if not key:
            raise RuntimeError("ANTHROPIC_API_KEY is not set (subscription login is not used)")
        env["ANTHROPIC_API_KEY"] = key
        if "ANTHROPIC_BASE_URL" not in parent_env:
            raise RuntimeError("ANTHROPIC_BASE_URL missing: Claude Code must go through the meter")
        env["ANTHROPIC_BASE_URL"] = parent_env["ANTHROPIC_BASE_URL"]
        # One model per result: background and subagent models are pinned to the same model
        for k in ("ANTHROPIC_MODEL", "ANTHROPIC_DEFAULT_HAIKU_MODEL", "ANTHROPIC_DEFAULT_SONNET_MODEL",
                  "ANTHROPIC_DEFAULT_OPUS_MODEL", "CLAUDE_CODE_SUBAGENT_MODEL"):
            env[k] = model
        env.update(
            CLAUDE_CODE_DISABLE_FAST_MODE="1",
            CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1",
            DISABLE_AUTOUPDATER="1",
            CLAUDE_CODE_DISABLE_CLAUDE_MDS="1",
            CLAUDE_CODE_DISABLE_AUTO_MEMORY="1",
        )
        return env

    def build_command(self, task, model: str, extra_allowed_tools: list[str],
                      max_budget_usd: float | None) -> list[str]:
        c = self.config
        cmd = [
            str(self.binary), "-p", task.prompt,
            "--model", model,
            "--max-turns", str(self.max_turns_for(task)),
            "--output-format", "json",
            "--no-session-persistence",
            "--strict-mcp-config",
            "--permission-mode", c["permission_mode"],
            "--permission-prompts", "none",
            "--tools", ",".join(c["tools"]),
            "--settings", json.dumps(c.get("settings", {})),
            "--allowedTools", *c["allowed_tools"], *extra_allowed_tools,
            "--disallowedTools", *c["disallowed_tools"],
        ]
        if max_budget_usd is not None:
            cmd += ["--max-budget-usd", f"{max_budget_usd:.4f}"]
        return cmd

    def run(self, task, workdir: Path, env: dict[str, str], model: str, seed: int,
            *, extra_allowed_tools: list[str] = (), max_budget_usd: float | None = None) -> AgentRun:
        policy = find_managed_policy()
        if policy:
            raise RuntimeError(f"managed Claude Code policy present, isolation broken: {policy}")
        self.version()
        home = Path(tempfile.mkdtemp(prefix="sob-cc-home-"))
        try:
            child_env = self.build_env(env, home, model)
            cmd = self.build_command(task, model, list(extra_allowed_tools), max_budget_usd)
            popen_kw: dict[str, Any] = {}
            if platform.system() == "Windows":
                popen_kw["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                popen_kw["start_new_session"] = True
            proc = subprocess.Popen(cmd, cwd=workdir, env=child_env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, **popen_kw)
            timed_out = False
            try:
                out, err = proc.communicate(timeout=self.timeout_for(task))
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill_tree(proc)
                out, err = proc.communicate(timeout=30)
            return self._parse(out, err, proc.returncode, timed_out, cmd)
        finally:
            shutil.rmtree(home, ignore_errors=True)

    def _parse(self, out: bytes, err: bytes, code: int | None, timed_out: bool, cmd: list[str]) -> AgentRun:
        stdout = out.decode("utf-8", errors="replace")
        stderr = err.decode("utf-8", errors="replace")
        shown = [a if i != 2 else "<prompt>" for i, a in enumerate(cmd)]
        log = mask_secrets(
            f"[claude-code] cmd={json.dumps(shown)}\n[exit] {code} timed_out={timed_out}\n"
            f"[stdout]\n{stdout}\n[stderr]\n{stderr}\n"
        )
        result: dict[str, Any] = {}
        for line in reversed(stdout.strip().splitlines()):
            try:
                cand = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(cand, dict) and cand.get("type") == "result":
                result = cand
                break
        ar = AgentRun(log=log, raw=result)
        if timed_out:
            ar.terminal_reason = "sob_timeout"
            ar.error = "agent_timeout"
            return ar
        if not result:
            ar.error = f"no_result_json (exit {code})"
            return ar
        ar.num_turns = result.get("num_turns")
        ar.terminal_reason = result.get("terminal_reason") or result.get("subtype")
        ar.permission_denials = len(result.get("permission_denials") or [])
        ar.self_reported_cost_usd = result.get("total_cost_usd")
        ar.fast_mode_state = result.get("fast_mode_state")
        if ar.fast_mode_state not in (None, "off"):
            ar.warnings.append(f"fast_mode_state:{ar.fast_mode_state}")
        if result.get("is_error") and ar.terminal_reason not in ("max_turns",):
            ar.warnings.append(f"agent_error:{ar.terminal_reason}")
        return ar
