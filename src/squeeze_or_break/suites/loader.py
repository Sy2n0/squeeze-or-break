"""태스크 세트 로더.

태스크 하나 = 디렉터리 하나:

    <task>/
      task.yaml     # id, prompt, check(파이썬 스크립트 경로), timeout_s
      files/        # 실행 전 workdir에 복사되는 초기 파일
      solution/     # (선택) 가짜 에이전트가 덮어쓰는 정답 파일
      check.py      # workdir를 cwd로 실행. 종료 코드 0이면 통과

check는 OS 호환성을 위해 셸 명령이 아닌 파이썬 스크립트로만 둔다.
"""

from __future__ import annotations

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

    @property
    def files_dir(self) -> Path | None:
        d = self.task_dir / "files"
        return d if d.is_dir() else None

    @property
    def solution_dir(self) -> Path | None:
        d = self.task_dir / "solution"
        return d if d.is_dir() else None

    def prepare(self, workdir: Path) -> None:
        """초기 파일을 workdir에 복사한다."""
        workdir.mkdir(parents=True, exist_ok=True)
        if self.files_dir is not None:
            shutil.copytree(self.files_dir, workdir, dirs_exist_ok=True)

    def check(self, workdir: Path) -> tuple[bool, str]:
        """check 스크립트를 실행해 (통과 여부, 출력)을 돌려준다."""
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
    )


def list_suites(root: Path = BUILTIN_SUITES_DIR) -> list[str]:
    return sorted(
        p.name for p in root.iterdir() if p.is_dir() and any(p.glob("*/task.yaml"))
    )


def load_suite(name_or_path: str, root: Path = BUILTIN_SUITES_DIR) -> list[Task]:
    """내장 스위트 이름이나 디렉터리 경로로 태스크 목록을 읽는다 (id 순)."""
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
