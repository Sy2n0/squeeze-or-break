"""Task suite loader.

One task = one directory:

    <task>/
      task.yaml     # id, prompt, check (path to a Python script), timeout_s (check limit),
                    # max_turns, agent_timeout_s (agent limit), git_init (commit the initial files)
      files/        # initial files copied into the workdir before the run
      solution/     # (optional) solution files the fake agent writes over the workdir
      check.py      # run with the workdir as cwd; exit code 0 means pass

Checks are Python scripts, not shell commands, for OS compatibility.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import yaml

BUILTIN_SUITES_DIR = Path(__file__).parent


@dataclass(frozen=True)
class Task:
    id: str
    prompt: str
    task_dir: Path
    check_script: Path
    timeout_s: float = 60.0
    max_turns: int | None = None
    agent_timeout_s: float | None = None
    git_init: bool = False

    @property
    def files_dir(self) -> Path | None:
        d = self.task_dir / "files"
        return d if d.is_dir() else None

    @property
    def solution_dir(self) -> Path | None:
        d = self.task_dir / "solution"
        return d if d.is_dir() else None

    def prepare(self, workdir: Path) -> None:
        """Copy the initial files into the workdir."""
        workdir.mkdir(parents=True, exist_ok=True)
        if self.files_dir is not None:
            shutil.copytree(self.files_dir, workdir, dirs_exist_ok=True)
        if self.git_init:
            _git_init(workdir)

    def check(self, workdir: Path) -> tuple[bool, str]:
        """Run the check script and return (passed, output)."""
        try:
            proc = subprocess.run(
                [sys.executable, str(self.check_script)],
                cwd=workdir,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.timeout_s,
            )
        except subprocess.TimeoutExpired:
            return False, f"check timed out after {self.timeout_s}s"
        return proc.returncode == 0, (proc.stdout or "") + (proc.stderr or "")


def _git_init(workdir: Path) -> None:
    """Commit the initial state so the agent can use git status/diff/log (deterministic author and time)."""
    git = shutil.which("git")
    if git is None:
        raise RuntimeError("git_init task requires git on PATH")
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "sob", "GIT_AUTHOR_EMAIL": "sob@localhost",
        "GIT_COMMITTER_NAME": "sob", "GIT_COMMITTER_EMAIL": "sob@localhost",
        "GIT_AUTHOR_DATE": "2026-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2026-01-01T00:00:00Z",
        "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull,
    }
    for args in (["init", "-q", "-b", "main"], ["add", "-A"],
                 ["-c", "core.autocrlf=false", "commit", "-q", "-m", "initial state"]):
        subprocess.run([git, *args], cwd=workdir, env=env, check=True, capture_output=True)


def load_task(task_dir: Path) -> Task:
    spec = yaml.safe_load((task_dir / "task.yaml").read_text(encoding="utf-8")) or {}
    for key in ("id", "prompt", "check"):
        if key not in spec:
            raise ValueError(f"{task_dir}/task.yaml: missing {key!r}")
    check = task_dir / spec["check"]
    if check.suffix != ".py":
        raise ValueError(f"{task_dir}: check must be a Python script, got {spec['check']!r}")
    if not check.is_file():
        raise ValueError(f"{task_dir}: check script not found: {check}")
    return Task(
        id=str(spec["id"]),
        prompt=str(spec["prompt"]).strip(),
        task_dir=task_dir,
        check_script=check,
        timeout_s=float(spec.get("timeout_s", 60.0)),
        max_turns=int(spec["max_turns"]) if "max_turns" in spec else None,
        agent_timeout_s=float(spec["agent_timeout_s"]) if "agent_timeout_s" in spec else None,
        git_init=bool(spec.get("git_init", False)),
    )


def list_suites(root: Path = BUILTIN_SUITES_DIR) -> list[str]:
    return sorted(
        p.name for p in root.iterdir() if p.is_dir() and any(p.glob("*/task.yaml"))
    )


def load_suite(name_or_path: str, root: Path = BUILTIN_SUITES_DIR) -> list[Task]:
    """Load tasks from a built-in suite name or a directory path (sorted by id)."""
    path = Path(name_or_path)
    suite_dir = path if path.is_dir() else root / name_or_path
    if not suite_dir.is_dir():
        raise ValueError(f"unknown suite: {name_or_path!r} (available: {list_suites(root)})")
    tasks = [load_task(p.parent) for p in sorted(suite_dir.glob("*/task.yaml"))]
    if not tasks:
        raise ValueError(f"suite has no tasks: {suite_dir}")
    ids = [t.id for t in tasks]
    if len(ids) != len(set(ids)):
        raise ValueError(f"duplicate task ids in {suite_dir}")
    return sorted(tasks, key=lambda t: t.id)
