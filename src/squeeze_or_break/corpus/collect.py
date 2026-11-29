"""레시피대로 공개 레포에서 명령을 실행해 corpus 샘플을 모은다.

레시피 (corpus/recipes/<id>.yaml)
    id, repo, commit, license
    samples:
      - id, kind (pytest | git-log | git-show | git-diff), category
        mutation: {file, find, replace, why}   # pytest: 결정적으로 버그를 넣어 실패 로그를 만든다
        args: [...]                            # 명령 인자 (kind별 기본 명령 뒤에 붙는다)

샘플 (corpus/samples/<sample_id>/)
    output.txt  # 에이전트가 볼 장황한 출력 (자리표시자로 치환, LF)
    facts.json  # 반드시 남아야 하는 정보 (구조화 부수 채널에서 추출, 같은 치환 적용)
    meta.json   # 출처·라이선스·명령·버전·sha256

수집 자체는 네트워크와 PC에 따라 달라질 수 있다. 그래서 수집 결과를 스냅샷으로 커밋하고,
측정은 항상 이 스냅샷으로 한다 (같은 입력 → 어느 PC에서든 같은 결과).
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .facts import Fact, fact_found, normalize, short_error
from .scrub import Scrubber, git_people

KINDS = ("pytest", "git-log", "git-show", "git-diff")
PACKAGE_ROOT = str(Path(__file__).resolve().parents[2])  # squeeze_or_break 패키지가 들어 있는 폴더
MAX_OUTPUT_BYTES = 400_000  # 이보다 크면 레시피를 좁힌다 (토큰 카운팅 요청 크기·레포 크기 관리)

# 출력 형식을 고정하는 환경. 사용자의 git 설정(이름·색상 등)이 섞이지 않게 전역 설정도 끈다.
FIXED_ENV = {
    "TZ": "UTC",
    "LANG": "C.UTF-8",
    "LC_ALL": "C.UTF-8",
    "NO_COLOR": "1",
    "COLUMNS": "120",
    "TERM": "dumb",
    "PYTHONHASHSEED": "0",
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTHONUTF8": "1",
    "PYTHONIOENCODING": "utf-8",
    "GIT_PAGER": "cat",
    "PAGER": "cat",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_TERMINAL_PROMPT": "0",
}
OS_ENV = ("PATH", "PATHEXT", "SYSTEMROOT", "SystemRoot", "WINDIR", "COMSPEC", "TEMP", "TMP",
          "HOME", "USERPROFILE")


class RecipeError(RuntimeError):
    pass


@dataclass
class Sample:
    sample_id: str
    output: str
    facts: list[Fact]
    meta: dict[str, Any]

    def save(self, root: Path) -> Path:
        d = root / self.sample_id
        d.mkdir(parents=True, exist_ok=True)
        (d / "output.txt").write_text(self.output, encoding="utf-8", newline="\n")
        (d / "facts.json").write_text(
            json.dumps({"sample_id": self.sample_id, "facts": [f.to_dict() for f in self.facts]},
                       ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8", newline="\n")
        (d / "meta.json").write_text(json.dumps(self.meta, ensure_ascii=False, indent=2) + "\n",
                                     encoding="utf-8", newline="\n")
        return d


def load_sample(d: Path) -> Sample:
    facts = json.loads((d / "facts.json").read_text(encoding="utf-8"))["facts"]
    return Sample(
        sample_id=d.name,
        output=(d / "output.txt").read_text(encoding="utf-8"),
        facts=[Fact(**f) for f in facts],
        meta=json.loads((d / "meta.json").read_text(encoding="utf-8")),
    )


def load_corpus(root: Path) -> list[Sample]:
    return [load_sample(d) for d in sorted(root.iterdir()) if (d / "facts.json").is_file()]


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def load_recipe(path: Path) -> dict[str, Any]:
    r = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    for k in ("id", "repo", "commit", "license", "samples"):
        if k not in r:
            raise RecipeError(f"{path}: missing {k!r}")
    ids = [s["id"] for s in r["samples"]]
    if len(ids) != len(set(ids)):
        raise RecipeError(f"{path}: duplicate sample ids")
    for s in r["samples"]:
        if s.get("kind") not in KINDS:
            raise RecipeError(f"{path}:{s.get('id')}: kind must be one of {KINDS}")
    return r


class Collector:
    def __init__(self, recipe: dict[str, Any], *, recipe_path: Path | None = None) -> None:
        self.recipe = recipe
        self.recipe_path = recipe_path
        self.git = shutil.which("git")
        if self.git is None:
            raise RecipeError("git is required")

    def env(self) -> dict[str, str]:
        env = {k: os.environ[k] for k in OS_ENV if k in os.environ}
        env["PATH"] = os.pathsep.join([str(Path(sys.executable).parent), env.get("PATH", "")])
        # pytest가 정답 추출 플러그인(squeeze_or_break.corpus.pytest_facts)을 찾을 수 있게
        # 이 패키지의 위치를 넣는다. (설치형 venv든, 소스를 마운트한 컨테이너든 같은 방식)
        env["PYTHONPATH"] = PACKAGE_ROOT
        env.update(FIXED_ENV)
        return env

    def _run(self, args: list[str], cwd: Path, env: dict[str, str], check: bool = True) -> subprocess.CompletedProcess:
        return subprocess.run(args, cwd=cwd, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, check=check, timeout=900)

    def cache_path(self, cache_root: Path) -> Path:
        return Path(cache_root).resolve() / f"{self.recipe['id']}.git"

    def fetch(self, cache_root: Path) -> Path:
        """레포를 bare clone으로 캐시에 받는다 (네트워크가 필요한 유일한 단계). 고정 커밋이 있는지 확인한다."""
        env = self.env()
        dest = self.cache_path(cache_root)
        if not dest.is_dir():
            dest.parent.mkdir(parents=True, exist_ok=True)
            self._run([self.git, "clone", "--bare", "--quiet", self.recipe["repo"], str(dest)],
                      dest.parent, env)
        if not self._has_commit(dest, env):
            self._run([self.git, "fetch", "--quiet", "origin", "+refs/heads/*:refs/heads/*", "--tags"],
                      dest, env)
        if not self._has_commit(dest, env):
            raise RecipeError(f"commit {self.recipe['commit']} not found in {self.recipe['repo']}")
        return dest

    def _has_commit(self, repo: Path, env) -> bool:
        p = self._run([self.git, "cat-file", "-e", f"{self.recipe['commit']}^{{commit}}"], repo, env,
                      check=False)
        return p.returncode == 0

    def checkout(self, dest: Path, repo_cache: Path | None = None) -> Path:
        env = self.env()
        repo = dest / "repo"
        source = self.recipe["repo"]
        if repo_cache is not None:
            cached = self.cache_path(repo_cache)
            if not cached.is_dir() or not self._has_commit(cached, env):
                raise RecipeError(f"{cached} missing or lacks the pinned commit; run `sob corpus fetch` first")
            source = str(cached.resolve())
        self._run([self.git, "clone", "--quiet", source, str(repo)], dest, env)
        self._run([self.git, "-c", "advice.detachedHead=false", "checkout", "--quiet",
                   self.recipe["commit"]], repo, env)
        head = self._run([self.git, "rev-parse", "HEAD"], repo, env).stdout.decode().strip()
        if head != self.recipe["commit"]:
            raise RecipeError(f"checkout gave {head}, want {self.recipe['commit']}")
        return repo

    def collect(self, only: set[str] | None = None, repo_cache: Path | None = None) -> list[Sample]:
        from ..containers import observed_interfaces

        if os.environ.get("SOB_REQUIRE_NO_NETWORK") == "1":
            ifaces = observed_interfaces()
            if ifaces is None or set(ifaces) - {"lo"}:
                # 네트워크를 끈 채 수집한다고 기록하려면 실제로 꺼져 있어야 한다 (fail-closed)
                raise RecipeError(f"network is not disabled in this container (interfaces: {ifaces})")
        tmp = Path(tempfile.mkdtemp(prefix="sob-corpus-"))
        try:
            repo = self.checkout(tmp, repo_cache)
            env = self.env()
            scrub = Scrubber.for_machine(workdir=repo)
            scrub.add_path(str(tmp), "<TMP>")
            names, emails = git_people(self.git, repo, env)
            scrub.add_git_people(names, emails)
            out = []
            for spec in self.recipe["samples"]:
                if only and spec["id"] not in only:
                    continue
                self._reset(repo, env)
                out.append(self._collect_one(spec, repo, env, scrub, tmp))
            return out
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def collect_pair(self, sample_id: str, wrap, repo_cache: Path | None = None
                     ) -> tuple[Sample, str, int]:
        """픽스처 방식: 같은 픽스처에서 원본 명령과 도구로 감싼 명령을 각각 실행한다.

        돌려주는 것: (원본 실행으로 만든 샘플(정답 포함), 도구 출력(같은 치환 적용), 도구 종료 코드).
        두 실행 모두 레포를 처음 상태로 되돌리고 같은 변이·명령·환경을 쓴다. 도구는 wrap(cmd)로만 끼어든다.
        """
        spec = next((s for s in self.recipe["samples"] if s["id"] == sample_id), None)
        if spec is None:
            raise RecipeError(f"{sample_id} not in recipe {self.recipe['id']}")
        tmp = Path(tempfile.mkdtemp(prefix="sob-fixture-"))
        try:
            repo = self.checkout(tmp, repo_cache)
            env = self.env()
            scrub = Scrubber.for_machine(workdir=repo)
            scrub.add_path(str(tmp), "<TMP>")
            names, emails = git_people(self.git, repo, env)
            scrub.add_git_people(names, emails)
            self._reset(repo, env)
            raw = self._collect_one(spec, repo, env, scrub, tmp)
            self._reset(repo, env)
            if spec["kind"] == "pytest":
                self._mutate(repo, spec)
            cmd, run_env = self._command(spec, repo, env, tmp)
            proc = self._run(list(wrap(cmd)), repo, run_env, check=False)
            return raw, self._finish_output(proc.stdout, spec["kind"], scrub), proc.returncode
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _reset(self, repo: Path, env: dict[str, str]) -> None:
        self._run([self.git, "checkout", "--quiet", "--", "."], repo, env)
        self._run([self.git, "clean", "-fdxq"], repo, env)

    # --- kind별 수집 ---------------------------------------------------------

    def _command(self, spec, repo: Path, env: dict[str, str], tmp: Path) -> tuple[list[str], dict[str, str]]:
        """샘플의 명령과 환경. 원본 실행과 도구 실행(픽스처 방식)이 똑같이 쓴다."""
        kind = spec["kind"]
        args = [str(a) for a in spec.get("args", [])]
        if kind == "pytest":
            env = dict(env, SOB_PYTEST_FACTS=str(tmp / f"{spec['id']}.pytest-facts.json"))
            if spec.get("pythonpath"):
                env["PYTHONPATH"] = os.pathsep.join(
                    [*(str(repo / p) for p in spec["pythonpath"]), PACKAGE_ROOT])
            return [sys.executable, "-m", "pytest", "-p", "squeeze_or_break.corpus.pytest_facts",
                    "-p", "no:cacheprovider", *args], env
        sub = {"git-log": "log", "git-show": "show", "git-diff": "diff"}[kind]
        return [self.git, sub, *args], env

    def _finish_output(self, raw: bytes, kind: str, scrub: Scrubber) -> str:
        """수집한 바이트를 저장할 텍스트로: 디코드 → 자리표시자 치환 → 실행마다 바뀌는 값 고정."""
        text = scrub(raw.decode("utf-8", errors="replace"))
        if kind == "pytest":
            text = scrub_pytest_duration(text)
        return text

    def _collect_one(self, spec, repo, env, scrub: Scrubber, tmp: Path) -> Sample:
        kind = spec["kind"]
        args = [str(a) for a in spec.get("args", [])]
        facts: list[Fact]
        mutation_note = self._mutate(repo, spec) if kind == "pytest" else None
        cmd, env = self._command(spec, repo, env, tmp)
        proc = self._run(cmd, repo, env, check=kind != "pytest")
        if kind == "pytest":
            facts = self._pytest_facts(Path(env["SOB_PYTEST_FACTS"]), repo)
        elif kind == "git-log":
            facts = self._git_log_facts(repo, env, args)
        elif kind == "git-show":
            facts = self._git_show_facts(repo, env, args)
        else:  # git-diff
            facts = self._git_diff_facts(repo, env, args)

        output = self._finish_output(proc.stdout, kind, scrub)
        facts = [Fact(f.id, f.kind, scrub(f.value), f.match, f.required) for f in facts]
        if len(output.encode("utf-8")) > MAX_OUTPUT_BYTES:
            raise RecipeError(f"{spec['id']}: output {len(output)} bytes > {MAX_OUTPUT_BYTES}")
        if not [f for f in facts if f.required]:
            raise RecipeError(f"{spec['id']}: no required facts extracted")
        # 정답은 원문(치환 후)에 반드시 있어야 한다. 없으면 추출 규칙이 틀린 것이므로 멈춘다.
        norm = normalize(output)
        missing = [f.id for f in facts if not fact_found(f, output, normalized=norm)]
        if missing:
            raise RecipeError(f"{spec['id']}: facts not found in raw output: {missing[:10]}")

        shown_cmd = ["python" if c == sys.executable else ("git" if c == self.git else c) for c in cmd]
        meta = {
            "sample_id": spec["id"],
            "kind": kind,
            "category": spec.get("category", kind),
            "recipe": self.recipe["id"],
            "repo": self.recipe["repo"],
            "commit": self.recipe["commit"],
            "license": self.recipe["license"],
            "command": [scrub(c) for c in shown_cmd],
            "mutation": mutation_note,
            "exit_code": proc.returncode,
            "output_sha256": sha256_text(output),
            "output_bytes": len(output.encode("utf-8")),
            "output_lines": output.count("\n"),
            "facts_required": sum(f.required for f in facts),
            "collected_at": datetime.now(timezone.utc).date().isoformat(),
            "collector": {
                "python": platform.python_version(),
                "pytest": _pytest_version() if kind == "pytest" else None,
                "git": self._run([self.git, "--version"], repo, env).stdout.decode().strip(),
                "platform": platform.system(),
                # docker: 고정 이미지 안에서 수집 (corpus/docker). host: 이 PC에서 직접 수집
                "runtime": os.environ.get("SOB_COLLECTOR_RUNTIME", "host"),
            },
            # 이미지 식별 정보(호스트가 넘김)와 이미지 안에 기록된 도구 버전
            "image": json.loads(os.environ["SOB_IMAGE_JSON"]) if os.environ.get("SOB_IMAGE_JSON") else None,
            "tools": _image_versions(),
            # 네트워크는 레포를 받는 fetch 단계에서만. 명령 실행(collect)은 차단된 상태여야 한다.
            "network": {
                "fetch": os.environ.get("SOB_FETCH_NETWORK", "host"),
                "collect": os.environ.get("SOB_NETWORK", "host"),
                "collect_interfaces": _interfaces(),
            },
            "env": {k: FIXED_ENV[k] for k in ("TZ", "LANG", "NO_COLOR", "COLUMNS", "TERM")},
        }
        # corpus는 Docker(Linux) 수집으로 통일한다. 그 밖의 수집본은 다시 수집할 대상으로 표시한다.
        c = meta["collector"]
        meta["recollect_pending"] = (
            None if (c["platform"] == "Linux" and c["runtime"] == "docker") else "docker-linux"
        )
        return Sample(spec["id"], output, facts, meta)

    def _mutate(self, repo: Path, spec) -> dict | None:
        m = spec.get("mutation")
        if not m:
            return None
        p = repo / m["file"]
        src = p.read_text(encoding="utf-8")
        if src.count(m["find"]) != 1:
            raise RecipeError(f"{spec['id']}: mutation target must occur exactly once in {m['file']}")
        p.write_text(src.replace(m["find"], m["replace"]), encoding="utf-8", newline="")
        return {"file": m["file"], "find": m["find"], "replace": m["replace"], "why": m.get("why")}

    def _pytest_facts(self, path: Path, repo: Path) -> list[Fact]:
        if not path.is_file():
            raise RecipeError("pytest facts plugin produced no output")
        data = json.loads(path.read_text(encoding="utf-8"))
        facts: list[Fact] = []
        seen: set[tuple[str, str]] = set()
        for i, f in enumerate(data["failures"]):
            def add(kind, value, match="substring"):
                if value and (kind, value) not in seen:
                    seen.add((kind, value))
                    facts.append(Fact(f"{kind}-{len(facts):03d}", kind, value, match, True))
            add("test_id", f["nodeid"])
            if f.get("subtest"):
                add("subtest", f["subtest"])
            add("error", short_error(f["message"]))
            # 예외가 난 위치가 레포 안이면 그것을, 아니면(표준 라이브러리 등) 트레이스백에서 레포 안의 마지막 위치를 쓴다
            candidates = [[f.get("path"), f.get("lineno")]] + list(reversed(f.get("locations") or []))
            for path, lineno in candidates:
                if not path or not lineno:
                    continue
                p = Path(path)
                p = p if p.is_absolute() else (repo / p)
                try:
                    rel = p.resolve().relative_to(repo.resolve())
                except ValueError:
                    continue
                add("location", f"{rel.as_posix()}:{lineno}")
                break
        if not facts:
            raise RecipeError("mutation produced no failing tests")
        return facts

    def _git(self, repo, env, *args) -> str:
        return self._run([self.git, *args], repo, env).stdout.decode("utf-8", errors="replace")

    def _git_log_facts(self, repo, env, args) -> list[Fact]:
        fmt = self._git(repo, env, "log", *args, "--format=%x01%H%x00%s")
        facts = []
        for rec in fmt.split("\x01"):
            rec = rec.strip("\n")
            if "\x00" not in rec:
                continue
            h, subj = rec.split("\x00", 1)
            subj = subj.splitlines()[0] if subj else ""
            facts.append(Fact(f"commit_hash-{len(facts):03d}", "commit_hash", h.strip(), "hash"))
            if subj.strip():
                facts.append(Fact(f"commit_subject-{len(facts):03d}", "commit_subject", subj.strip()))
        return facts

    def _git_show_facts(self, repo, env, args) -> list[Fact]:
        rev = [a for a in args if not a.startswith("-")][:1] or ["HEAD"]
        h, subj = self._git(repo, env, "show", "-s", "--format=%H%x00%s", rev[0]).strip().split("\x00", 1)
        facts = [Fact("commit_hash-000", "commit_hash", h, "hash"),
                 Fact("commit_subject-001", "commit_subject", subj.strip())]
        for path in self._git(repo, env, "show", "--format=", "--name-only", "-z", rev[0]).split("\x00"):
            if path.strip():
                facts.append(Fact(f"changed_file-{len(facts):03d}", "changed_file", path.strip()))
        return facts

    def _git_diff_facts(self, repo, env, args) -> list[Fact]:
        facts: list[Fact] = []
        for path in self._git(repo, env, "diff", "--name-only", "-z", *args).split("\x00"):
            if path.strip():
                facts.append(Fact(f"changed_file-{len(facts):03d}", "changed_file", path.strip()))
        # 각 파일에서 처음 추가된 의미 있는 줄 하나 (무엇이 바뀌었는지)
        current, taken = None, set()
        for line in self._git(repo, env, "diff", "-U0", *args).splitlines():
            if line.startswith("+++ b/"):
                current = line[6:]
            elif line.startswith("+") and not line.startswith("+++") and current and current not in taken:
                text = line[1:].strip()
                if len(text) >= 8:
                    taken.add(current)
                    facts.append(Fact(f"changed_line-{len(facts):03d}", "changed_line", text))
        return facts


_PYTEST_SUMMARY = re.compile(
    r"^(=+) (?P<title>.*?\bin )\d+(?:\.\d+)?s(?: \(\d+:\d{2}:\d{2}\))?(?P<rest>.*?) (=+)$")


def scrub_pytest_duration(text: str, width: int = int(FIXED_ENV["COLUMNS"])) -> str:
    """pytest 요약 줄의 경과 시간("in 4.25s", "in 65.33s (0:01:05)")을 <TIME>으로 바꾼다.

    pytest는 요약 줄을 '='로 가운데 정렬하므로, 시간 글자 수에 따라 '=' 개수가 달라진다.
    그래서 pytest와 같은 규칙(_pytest/_io/terminalwriter.py의 sep)으로 줄을 다시 맞춘다.
    """
    out = []
    for line in text.split("\n"):
        m = _PYTEST_SUMMARY.match(line)
        if m and ("passed" in line or "failed" in line or "error" in line or "skipped" in line):
            title = f"{m.group('title')}<TIME>{m.group('rest')}"
            n = max((width - len(title) - 2) // 2, 1)
            fill = "=" * n
            line = f"{fill} {title} {fill}"
            if len(line) + 1 <= width:
                line += "="
        out.append(line)
    return "\n".join(out)


def _image_versions() -> dict | None:
    from ..containers import image_versions

    return image_versions()


def _interfaces() -> list[str] | None:
    if os.environ.get("SOB_COLLECTOR_RUNTIME") != "docker":
        return None  # 호스트 수집에서는 의미가 없다
    from ..containers import observed_interfaces

    return observed_interfaces()


def _pytest_version() -> str | None:
    try:
        import pytest

        return pytest.__version__
    except ImportError:
        return None
