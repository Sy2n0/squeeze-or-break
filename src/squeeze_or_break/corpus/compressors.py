"""Compressor interface for corpus mode.

A tool takes one sample and returns the compressed text. How it is attached (method):
- identity: no compression (baseline)
- snapshot: the stored output text is fed to the tool (tools that take text, proxy tools)
- fixture:  the recipe is run again inside the tool image (tools that run commands themselves, e.g. RTK)

For recoverable preservation, a tool may return as `recovered` the original text it lets an agent get back
**at measurement time** through a pointer it left in its output (e.g. "full log at X"). Same rule for every tool:
the pointer must be visible in the output, and only content actually read through it counts.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path

from .collect import Sample


@dataclass
class Compressed:
    text: str
    recovered: list[str] = field(default_factory=list)  # originals recovered through pointers in the output
    pointers: list[str] = field(default_factory=list)  # pointer strings found in the output (for the record)
    error: str | None = None
    # Fixture method: raw command output and its facts from the same fixture and run. If set, it is the baseline instead of the stored snapshot.
    baseline: Sample | None = None
    command: str | None = None  # the command the tool actually ran (fixture method, for the record)


class Compressor(ABC):
    name: str
    method: str  # identity | snapshot | fixture
    image: str | None = None  # measurement image (key in containers.TOOLS). None means sob-runtime
    notes: str = ""  # printed as a report footnote (known behavior of the tool)
    # Optional context for the README top block: documented tool behavior that explains a result (prose with an
    # evidence link, no measured numbers), followed by generated "changed n/N" counts for these output types.
    readme_context: str = ""
    context_categories: tuple[str, ...] = ()

    @abstractmethod
    def version(self) -> str: ...

    def describe(self) -> dict:
        return {"name": self.name, "method": self.method, "version": self.version(), "image": self.image,
                "notes": self.notes}

    @abstractmethod
    def compress(self, sample: Sample) -> Compressed: ...


class IdentityCompressor(Compressor):
    """No compression. The measurement is correct only if this gives 0% reduction and 100% preservation."""

    name = "identity"
    method = "identity"

    def version(self) -> str:
        from .. import __version__

        return f"builtin-{__version__}"

    def compress(self, sample: Sample) -> Compressed:
        return Compressed(sample.output)


class FixtureCompressor(Compressor):
    """Common part of tools that run commands themselves. Subclasses define wrap() (e.g. ["rtk", *cmd]).

    For each sample the recipe is run again, pairing the raw command output (baseline) with the tool output.
    The stored snapshot is not used for comparison: the raw output of the fixture the tool ran in is the baseline.
    Repositories come only from the cache filled by `sob corpus fetch` (no network during measurement).

    Tool state (config, history, recovery store) lives in a new temporary folder (state) for every compression. HOME and
    XDG folders point there, so state from one run never leaks into the next. Recovery runs in the same state.
    """

    method = "fixture"

    def __init__(self, recipes_dir: Path = Path("corpus/recipes"),
                 repo_cache: Path = Path(".sob/cache/repos")) -> None:
        self.recipes_dir = Path(recipes_dir)
        self.repo_cache = Path(repo_cache)
        self.last_command: str | None = None  # the tool command actually run (for the record)

    @abstractmethod
    def wrap(self, cmd: list[str], env: dict[str, str]) -> list[str]:
        """Turn the command the agent typed (cmd) into what the tool actually runs. env is the tool's environment."""

    def tool_env(self, state: Path) -> dict[str, str]:
        """Environment added to the tool run only. Default: tool state goes to the state folder."""
        return {"HOME": str(state), "XDG_CONFIG_HOME": str(state / ".config"),
                "XDG_DATA_HOME": str(state / ".local/share"), "XDG_CACHE_HOME": str(state / ".cache"),
                "XDG_STATE_HOME": str(state / ".local/state")}

    def recover(self, text: str, env: dict[str, str], cwd: Path) -> tuple[list[str], list[str]]:
        """Recover originals through pointers left in the output. Returns (pointer list, recovered texts). Default: none.
        Called while the fixture still exists (same state, same working folder). text is the tool output before substitution."""
        return [], []

    def compress(self, sample: Sample) -> Compressed:
        import shutil
        import tempfile

        from .collect import Collector, RecipeError, load_recipe

        state = Path(tempfile.mkdtemp(prefix=f"sob-{self.name}-state-"))
        try:
            env = self.tool_env(state)
            recipe = load_recipe(self.recipes_dir / f"{sample.meta['recipe']}.yaml")
            collector = Collector(recipe)
            raw, out, code = collector.collect_pair(sample.sample_id, self.wrap, self.repo_cache, tool_env=env,
                                                    recover=self.recover)
            pointers, recovered = collector.recovered
        except RecipeError as e:
            return Compressed("", error=f"fixture: {e}")
        finally:
            shutil.rmtree(state, ignore_errors=True)
        return Compressed(out, recovered=recovered, pointers=pointers, baseline=raw, command=self.last_command,
                          error=None if out.strip() else f"empty tool output (exit {code})")


def _run_text(args: list[str], env: dict[str, str] | None = None,
              cwd: Path | None = None) -> "subprocess.CompletedProcess[str]":
    import subprocess

    return subprocess.run(args, env=env, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=300)


class RtkCompressor(FixtureCompressor):
    """RTK (https://github.com/rtk-ai/rtk). Image: docker/tools/rtk (v1.2.1, default edition).

    Same as the hook: the Claude Code hook (hooks/claude/rtk-rewrite.sh) passes the agent's command to `rtk rewrite`,
    runs the rewritten command if one comes back (exit code 0 or 3), and runs the original command on exit code 1.
    This does exactly the same. Settings are the official defaults (no config file is created).
    Telemetry is off by default (nothing is sent before consent) and RTK_TELEMETRY_DISABLED=1 turns it off again.
    The measurement container runs with --network none.

    Recovery: `rtk recall <hash> --full` is run for each recovery hint in the output; only what it returns counts.
    """

    name = "rtk"
    image = "rtk"
    notes = "recovery is measured with `rtk recall <id> --full` for each pointer in the output."

    def version(self) -> str:
        p = _run_text(["rtk", "--version"])
        return p.stdout.strip() or "unknown"

    def tool_env(self, state: Path) -> dict[str, str]:
        return {**super().tool_env(state), "RTK_TELEMETRY_DISABLED": "1"}

    def wrap(self, cmd: list[str], env: dict[str, str]) -> list[str]:
        import shlex

        typed = shlex.join(cmd)
        p = _run_text(["rtk", "rewrite", typed], env)
        if p.returncode in (0, 3) and p.stdout.strip():
            self.last_command = p.stdout.strip()
            return ["sh", "-c", self.last_command]
        if p.returncode == 1:  # no RTK filter for this command: the hook runs the original command unchanged
            self.last_command = f"(passthrough) {typed}"
            return cmd
        raise RuntimeError(f"rtk rewrite exit {p.returncode}: {p.stdout.strip()} {p.stderr.strip()}")

    def recover(self, text: str, env: dict[str, str], cwd: Path) -> tuple[list[str], list[str]]:
        import re

        hashes = list(dict.fromkeys(re.findall(r"rtk recall ([0-9a-f]{6,64})", text)))
        recovered = []
        for h in hashes:
            p = _run_text(["rtk", "recall", h, "--full"], env, cwd)
            if p.returncode == 0 and p.stdout.strip():
                recovered.append(p.stdout)
        return [f"rtk recall {h}" for h in hashes], recovered


class SqueezCompressor(FixtureCompressor):
    """squeez (https://github.com/claudioemmanuel/squeez, Apache-2.0). Image: docker/tools/squeez (v1.50.0).

    Same as the hook: the Claude Code PreToolUse hook (hooks/pretooluse.sh) passes the hook JSON to `squeez hook
    pre-tool-use` and runs the returned `updatedInput.command` (= `squeez wrap --session <id> '<cmd>'`). This passes
    the same JSON and runs the command the hook produced. With no output (command left out by the safety gate) the original runs.
    Settings are the official defaults. State (~/.claude/squeez) is a new folder for every compression, so memory across
    calls (deduplication etc.) is not measured: only the output of one command is measured.

    Recovery: for every `[squeez: ... key="<id>" ...]` marker in the output, `squeez_retrieve` of the squeez MCP server
    (`squeez mcp`) is actually called; only what it returns counts.
    """

    name = "squeez"
    image = "squeez"
    session = "sob-measure"
    notes = ("measured one command at a time, each in a new session with a fresh state directory; recovery with "
             "`squeez_retrieve` through `squeez mcp`.")

    def version(self) -> str:
        p = _run_text(["squeez", "--version"])
        return p.stdout.strip() or "unknown"

    def wrap(self, cmd: list[str], env: dict[str, str]) -> list[str]:
        import json
        import shlex
        import subprocess

        typed = shlex.join(cmd)
        payload = {"session_id": self.session, "hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "tool_input": {"command": typed}}
        p = subprocess.run(["squeez", "hook", "pre-tool-use"], input=json.dumps(payload), env=env,
                           capture_output=True, text=True, encoding="utf-8", timeout=120)
        new = None
        if p.stdout.strip():
            out = json.loads(p.stdout)
            new = out.get("hookSpecificOutput", {}).get("updatedInput", {}).get("command")
        if not new:
            self.last_command = f"(passthrough) {typed}"
            return cmd
        self.last_command = new
        return ["sh", "-c", new]

    def recover(self, text: str, env: dict[str, str], cwd: Path) -> tuple[list[str], list[str]]:
        import json
        import re
        import subprocess

        keys = list(dict.fromkeys(re.findall(r'squeez_retrieve with key="([0-9a-f]{8,64})"', text)))
        if not keys:
            return [], []
        reqs = [{"jsonrpc": "2.0", "id": 0, "method": "initialize",
                 "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                            "clientInfo": {"name": "sob", "version": "0"}}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"}]
        reqs += [{"jsonrpc": "2.0", "id": i + 1, "method": "tools/call",
                  "params": {"name": "squeez_retrieve", "arguments": {"key": k}}} for i, k in enumerate(keys)]
        p = subprocess.run(["squeez", "mcp"], input="".join(json.dumps(r) + "\n" for r in reqs), env=env, cwd=cwd,
                           capture_output=True, text=True, encoding="utf-8", timeout=120)
        recovered = []
        for line in p.stdout.splitlines():
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg.get("id"), int) and msg["id"] >= 1 and not msg.get("result", {}).get("isError"):
                recovered += [c.get("text", "") for c in msg.get("result", {}).get("content", [])
                              if c.get("type") == "text"]
        return [f'squeez_retrieve key="{k}"' for k in keys], [r for r in recovered if r.strip()]


class TokenjuiceCompressor(FixtureCompressor):
    """tokenjuice (https://github.com/vincentkoc/tokenjuice, MIT). Image: docker/tools/tokenjuice (0.11.2, npm).

    Same as the hook: `tokenjuice install claude-code` (the README's setup route for Claude Code) writes a PreToolUse
    hook for the Bash tool into ~/.claude/settings.json. For every compression this runs that install in the fresh
    state folder, reads the hook command it wrote, passes it the hook JSON and runs the returned
    `updatedInput.command` (= `tokenjuice wrap --keep-failures --source claude-code -- <shell> -lc '<cmd>'`). With no
    output the original runs (passthrough). A failed install or a missing hook is an error, not a passthrough.
    Settings are the official defaults (TOKENJUICE_STATS is not set). Raw output storage is off by default (`--store`),
    so there is no recovery pointer to follow.
    """

    name = "tokenjuice"
    image = "tokenjuice"
    session = "sob-measure"
    notes = ("measured one command at a time with a fresh state directory, through the hook that "
             "`tokenjuice install claude-code` writes.")
    readme_context = ("Its default Claude Code hook runs commands with `tokenjuice wrap --keep-failures`, which keeps "
                      "the output of failing commands unchanged ([hook code](evidence/tokenjuice-source/output.txt)); "
                      "the pytest, tsc and eslint commands of this corpus exit non-zero (`exit_code` in each sample's "
                      "`meta.json`), so tokenjuice leaves those samples unchanged by design.")
    context_categories = ("pytest-failure", "tsc", "eslint")

    def version(self) -> str:
        out = _run_text(["tokenjuice", "--version"]).stdout.strip()
        if not out:
            return "unknown"
        return out if out.startswith("tokenjuice") else f"tokenjuice {out}"

    @staticmethod
    def hook_command(env: dict[str, str]) -> str:
        """Run `tokenjuice install claude-code` with env and return the PreToolUse Bash hook command it wrote."""
        import json

        p = _run_text(["tokenjuice", "install", "claude-code"], env=env)
        if p.returncode != 0:
            raise RuntimeError(f"tokenjuice install claude-code failed (exit {p.returncode}): {p.stderr.strip()[:300]}")
        home = env.get("CLAUDE_CONFIG_DIR") or env.get("CLAUDE_HOME") or str(Path(env["HOME"]) / ".claude")
        settings = json.loads((Path(home) / "settings.json").read_text(encoding="utf-8"))
        commands = [h["command"] for group in settings.get("hooks", {}).get("PreToolUse", [])
                    if group.get("matcher") == "Bash" for h in group.get("hooks", [])
                    if h.get("type") == "command" and "claude-code-pre-tool-use" in h.get("command", "")]
        if len(commands) != 1:
            raise RuntimeError(f"expected one tokenjuice PreToolUse hook in settings.json, found {len(commands)}")
        return commands[0]

    def wrap(self, cmd: list[str], env: dict[str, str]) -> list[str]:
        import json
        import shlex
        import subprocess

        typed = shlex.join(cmd)
        payload = {"session_id": self.session, "hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "tool_input": {"command": typed}}
        p = subprocess.run(["sh", "-c", self.hook_command(env)], input=json.dumps(payload), env=env,
                           capture_output=True, text=True, encoding="utf-8", timeout=120)
        if p.returncode != 0:
            raise RuntimeError(f"tokenjuice hook failed (exit {p.returncode}): {p.stderr.strip()[:300]}")
        new = None
        if p.stdout.strip():
            new = json.loads(p.stdout).get("hookSpecificOutput", {}).get("updatedInput", {}).get("command")
        if not new:
            self.last_command = f"(passthrough) {typed}"
            return cmd
        self.last_command = new
        return ["sh", "-c", new]


COMPRESSORS: dict[str, type[Compressor]] = {c.name: c for c in (IdentityCompressor, RtkCompressor,
                                                                 SqueezCompressor, TokenjuiceCompressor)}

# Proxy tools are defined in their own modules and register themselves in COMPRESSORS (only the module is imported, so either can be imported first)
from . import headroom_proxy  # noqa: E402,F401


def __getattr__(name: str):
    if name == "HeadroomCompressor":
        return headroom_proxy.HeadroomCompressor
    raise AttributeError(name)


def get_compressor(name: str) -> Compressor:
    try:
        return COMPRESSORS[name]()
    except KeyError:
        raise ValueError(f"unknown compressor {name!r} (available: {sorted(COMPRESSORS)})") from None
