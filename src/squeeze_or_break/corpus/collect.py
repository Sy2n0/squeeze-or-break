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

KINDS = ("pytest", "git-log", "git-show", "git-diff", "command")
GIT_KINDS = ("git-log", "git-show", "git-diff")
CLOCKED_PROGRAMS = ("ls", "git")  # 출력이 "지금"에 따라 달라지는 프로그램 (고정 시계를 건다)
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
    # npm: 업데이트 알림은 네트워크를 쓰고 실행마다 달라진다. 그 밖의 npm 출력은 기본값 그대로 둔다.
    "NPM_CONFIG_UPDATE_NOTIFIER": "false",
}
OS_ENV = ("PATH", "PATHEXT", "SYSTEMROOT", "SystemRoot", "WINDIR", "COMSPEC", "TEMP", "TMP",
          "HOME", "USERPROFILE")


FAKETIME_LIB = "/usr/lib/x86_64-linux-gnu/faketime/libfaketime.so.1"
CLOCK_OFFSET_S = 86400  # 고정 시계 = 고정 커밋 시각 + 1일
REPOLESS_CLOCK = "2026-11-30 00:00:00"  # 레포 없는 레시피의 기본 고정 시각 (UTC)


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
    for k in ("id", "license", "samples"):
        if k not in r:
            raise RecipeError(f"{path}: missing {k!r}")
    if r.get("repo") and not r.get("commit"):
        raise RecipeError(f"{path}: repo needs a pinned commit")
    ids = [s["id"] for s in r["samples"]]
    if len(ids) != len(set(ids)):
        raise RecipeError(f"{path}: duplicate sample ids")
    for s in r["samples"]:
        if s.get("kind") not in KINDS:
            raise RecipeError(f"{path}:{s.get('id')}: kind must be one of {KINDS}")
        if s["kind"] in GIT_KINDS and not r.get("repo"):
            raise RecipeError(f"{path}:{s['id']}: git samples need a repo")
        if s["kind"] == "command" and not s.get("run"):
            raise RecipeError(f"{path}:{s['id']}: command samples need `run`")
    return r


class Collector:
    def __init__(self, recipe: dict[str, Any], *, recipe_path: Path | None = None) -> None:
        self.recipe = recipe
        self.recipe_path = recipe_path
        self.git = shutil.which("git")
        if self.git is None:
            raise RecipeError("git is required")
        self._cache_root: Path | None = None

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

    def prefetch_root(self, cache_root: Path) -> Path:
        return Path(cache_root).resolve().parent / "prefetch" / self.recipe["id"]

    def fetch(self, cache_root: Path) -> Path:
        """네트워크가 필요한 일을 모두 여기서 한다: 레포 bare clone + 레시피의 prefetch 단계.

        prefetch: 패키지 내려받기 등 (예: pip download, npm ci). 결과는 캐시에 두고, collect는 네트워크 없이 쓴다.
        """
        env = self.env()
        dest = self._fetch_repo(cache_root, env) if self.recipe.get("repo") else None
        for pf in self.recipe.get("prefetch", []):
            self._prefetch(pf, cache_root, env)
        return dest or self.prefetch_root(cache_root)

    def _prefetch(self, pf: dict, cache_root: Path, env: dict[str, str]) -> None:
        out = self.prefetch_root(cache_root) / pf["id"]
        stamp = hashlib.sha256(json.dumps(pf, sort_keys=True).encode()).hexdigest()
        marker = out / ".sob-prefetch"
        if marker.is_file() and marker.read_text(encoding="utf-8").strip() == stamp:
            return
        shutil.rmtree(out, ignore_errors=True)
        out.mkdir(parents=True)
        tmp = Path(tempfile.mkdtemp(prefix="sob-prefetch-"))
        try:
            repo = self.checkout(tmp, cache_root if self.recipe.get("repo") else None)
            self._apply_mutations(repo, pf)
            cmd = [self._resolve(a, repo=repo, tmp=tmp, out=out, cache_root=cache_root) for a in pf["run"]]
            proc = self._run(cmd, repo, {**env, **pf.get("env", {})}, check=False)
            if proc.returncode != 0:
                raise RecipeError(f"prefetch {pf['id']} failed ({proc.returncode}): "
                                  + proc.stdout.decode("utf-8", errors="replace")[-1500:])
            for keep in pf.get("keep", []):  # 레포 안에 생긴 결과물(예: node_modules)을 캐시로 옮긴다
                src = repo / keep
                if src.exists():
                    shutil.move(str(src), str(out / keep))
            self._check_prefetch_lock(pf, out)
            marker.write_text(stamp + "\n", encoding="utf-8")
        finally:
            if (tmp / "repo").is_dir():
                self._unlink(tmp / "repo")
            shutil.rmtree(tmp, ignore_errors=True)

    def _check_prefetch_lock(self, pf: dict, out: Path) -> None:
        """내려받은 파일(이름·sha256)을 lock과 비교한다. 처음이면 lock을 만들고, 다르면 멈춘다.

        의존성 버전은 받는 시점에 따라 바뀔 수 있다. lock이 있으면 같은 파일만 허용해 재현성을 지킨다.
        node_modules처럼 package-lock.json이 이미 고정하는 큰 결과물은 `lock: false`로 뺀다.
        """
        if pf.get("lock", True) is False or self.recipe_path is None:
            return
        files = {}
        for p in sorted(out.rglob("*")):
            if p.is_file() and p.name != ".sob-prefetch":
                files[p.relative_to(out).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
        lock_path = Path(self.recipe_path).parent / "locks" / f"{self.recipe['id']}.{pf['id']}.json"
        if lock_path.is_file():
            want = json.loads(lock_path.read_text(encoding="utf-8"))["files"]
            if want != files:
                diff = sorted(set(want.items()) ^ set(files.items()))[:6]
                raise RecipeError(f"prefetch {pf['id']} differs from {lock_path.as_posix()} "
                                  f"(e.g. {diff}); delete the lock only if you mean to accept new files")
        else:
            lock_path.parent.mkdir(parents=True, exist_ok=True)
            lock_path.write_text(json.dumps({"recipe": self.recipe["id"], "prefetch": pf["id"],
                                             "run": pf["run"], "files": files}, indent=2) + "\n",
                                 encoding="utf-8", newline="\n")

    def _fetch_repo(self, cache_root: Path, env: dict[str, str]) -> Path:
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
        if not self.recipe.get("repo"):
            repo.mkdir(parents=True)  # 레포 없는 레시피 (예: pip 설치): 빈 작업 폴더
            return repo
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
        self._cache_root = repo_cache
        tmp = Path(tempfile.mkdtemp(prefix="sob-corpus-"))
        try:
            repo = self.checkout(tmp, repo_cache)
            env = self._clocked(self.env(), repo)
            scrub = self._scrubber(repo, tmp, env, repo_cache)
            out = []
            for spec in self.recipe["samples"]:
                if only and spec["id"] not in only:
                    continue
                self._reset(repo, env)
                out.append(self._collect_one(spec, repo, env, scrub, tmp))
            return out
        finally:
            if (tmp / "repo").is_dir():
                self._unlink(tmp / "repo")
            shutil.rmtree(tmp, ignore_errors=True)

    def clock(self, repo: Path) -> str:
        """레시피 명령이 보는 고정 시각 (UTC). 레포가 있으면 고정 커밋 시각 + 1일, 없으면 recipe의 `clock` 또는 기본값.

        git의 상대 날짜("4 weeks ago")와 ls -l의 날짜 형식(6개월이 지나면 시각 대신 연도)이 수집·측정 날짜에 따라
        달라지지 않게 한다. 원본 실행과 도구 실행이 같은 시계를 본다.
        """
        if self.recipe.get("repo"):
            ts = int(self._run([self.git, "show", "-s", "--format=%ct", self.recipe["commit"]], repo,
                               self.env()).stdout.decode().strip()) + CLOCK_OFFSET_S
            return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        return str(self.recipe.get("clock", REPOLESS_CLOCK))

    def _clocked(self, env: dict[str, str], repo: Path) -> dict[str, str]:
        """고정 시계를 준비한다 (env는 그대로 돌려준다). 실제로 거는 것은 _command가 시계가 필요한 명령에만 한다.

        Docker 수집·측정에서는 libfaketime이 반드시 있어야 한다 (없으면 멈춘다). 호스트(테스트)에서는 없으면
        시계를 고정하지 않고 meta의 clock을 null로 남긴다.
        """
        self.clock_value = None
        self._clock_env: dict[str, str] = {}
        if not Path(FAKETIME_LIB).is_file():
            if os.environ.get("SOB_COLLECTOR_RUNTIME") == "docker":
                raise RecipeError(f"{FAKETIME_LIB} missing in the image; rebuild sob-runtime")
            return env
        self.clock_value = self.clock(repo)
        # 멈춘 시계 (단조 시계는 그대로). git·ls만 받으므로 sleep·시간 제한을 쓰는 프로그램(pytest 등)에는 걸지 않는다.
        # 모든 명령에 걸었더니 more-itertools의 시간 테스트가 가짜로 실패하거나("멈춘 시계") 바쁜 반복에 빠졌다("흐르는 시계").
        self._clock_env = {"LD_PRELOAD": FAKETIME_LIB, "FAKETIME": self.clock_value,
                           "FAKETIME_DONT_FAKE_MONOTONIC": "1"}
        return env

    def needs_clock(self, spec) -> bool:
        """출력이 '지금'에 따라 달라지는 명령: git(상대 날짜 %ar), ls(6개월 기준 날짜 형식)."""
        if spec["kind"] in GIT_KINDS:
            return True
        return spec["kind"] == "command" and Path(str(spec["run"][0])).name in CLOCKED_PROGRAMS

    def agent_command(self, cmd: list[str]) -> list[str]:
        """에이전트가 셸에 치는 형태의 명령: 실행 파일의 절대 경로를 이름으로 바꾼다 (python, git).

        hook형 도구는 에이전트가 친 명령 문자열을 보고 바꾼다. 절대 경로로 넘기면 어떤 도구도 알아보지 못하므로
        레시피에 적힌 그대로의 이름을 넘긴다. 실행 결과는 같다 (env의 PATH 맨 앞이 이 파이썬의 폴더다).
        """
        if not cmd:
            return cmd
        head = {sys.executable: "python", self.git: "git"}.get(cmd[0], cmd[0])
        return [head, *cmd[1:]]

    def collect_pair(self, sample_id: str, wrap, repo_cache: Path | None = None,
                     tool_env: dict[str, str] | None = None, recover=None) -> tuple[Sample, str, int]:
        """픽스처 방식: 같은 픽스처에서 원본 명령과 도구로 감싼 명령을 각각 실행한다.

        돌려주는 것: (원본 실행으로 만든 샘플(정답 포함), 도구 출력(같은 치환 적용), 도구 종료 코드).
        두 실행 모두 레포를 처음 상태로 되돌리고 같은 변이·명령·환경을 쓴다. 도구는 wrap(agent_command(cmd))로만
        끼어든다. tool_env는 도구 실행에만 더하는 환경변수다 (예: 텔레메트리 끄기, 도구 상태 폴더).

        recover(out, env)를 주면 픽스처가 남아 있는 동안 도구의 복구 수단을 실행한다. 되찾은 텍스트에도 같은
        치환을 적용해 `self.recovered = (포인터 목록, 텍스트 목록)`에 둔다.
        """
        self.recovered: tuple[list[str], list[str]] = ([], [])
        spec = next((s for s in self.recipe["samples"] if s["id"] == sample_id), None)
        if spec is None:
            raise RecipeError(f"{sample_id} not in recipe {self.recipe['id']}")
        self._cache_root = repo_cache
        tmp = Path(tempfile.mkdtemp(prefix="sob-fixture-"))
        try:
            repo = self.checkout(tmp, repo_cache)
            env = self._clocked(self.env(), repo)
            scrub = self._scrubber(repo, tmp, env, repo_cache)
            self._reset(repo, env)
            raw = self._collect_one(spec, repo, env, scrub, tmp)
            self._reset(repo, env)
            if spec["kind"] in ("pytest", "command"):
                self._apply_mutations(repo, spec)
            self._link(repo, spec)
            cmd, run_env = self._command(spec, repo, env, tmp)
            run_env = {**run_env, **(tool_env or {})}
            proc = self._run(list(wrap(self.agent_command(cmd), run_env)), repo, run_env, check=False)
            out = self._finish_output(proc.stdout, spec["kind"], scrub)
            if recover is not None:
                pointers, texts = recover(proc.stdout.decode("utf-8", errors="replace"), run_env, repo)
                self.recovered = (pointers, [self._finish_output(x.encode("utf-8"), spec["kind"], scrub)
                                             for x in texts])
            return raw, out, proc.returncode
        finally:
            if (tmp / "repo").is_dir():
                self._unlink(tmp / "repo")
            shutil.rmtree(tmp, ignore_errors=True)

    def _fix_mtimes(self, repo: Path, env: dict[str, str]) -> None:
        """clone한 시각이 아니라 고정 커밋의 시각으로 파일 수정 시각을 맞춘다 (ls -l 출력이 수집마다 같도록)."""
        ts = int(self._run([self.git, "show", "-s", "--format=%ct", "HEAD"], repo, env).stdout.decode().strip())
        for root, dirs, files in os.walk(repo, topdown=False):
            if ".git" in Path(root).relative_to(repo).parts[:1]:
                continue
            for n in files + dirs:
                p = Path(root) / n
                if ".git" in p.relative_to(repo).parts[:1]:
                    continue
                if p.is_symlink():
                    # 링크 자체의 시각 (ls -l이 링크의 시각을 찍는다). 대상은 따라가지 않는다.
                    if os.utime in os.supports_follow_symlinks:
                        os.utime(p, (ts, ts), follow_symlinks=False)
                    continue
                os.utime(p, (ts, ts))
        os.utime(repo, (ts, ts))

    def _scrubber(self, repo: Path, tmp: Path, env: dict[str, str], repo_cache: Path | None) -> Scrubber:
        scrub = Scrubber.for_machine(workdir=repo)
        scrub.add_path(str(tmp), "<TMP>")
        if repo_cache is not None:
            scrub.add_path(str(Path(repo_cache).resolve().parent), "<CACHE>")
        if self.recipe.get("repo"):
            names, emails = git_people(self.git, repo, env)
            scrub.add_git_people(names, emails)
        return scrub

    def _reset(self, repo: Path, env: dict[str, str]) -> None:
        self._unlink(repo)
        # 레포 밖의 작업 공간({tmp}: 예 pip --target {tmp}/site, --report {tmp}/report.json)도 비운다.
        # 비우지 않으면 앞 샘플의 결과가 남아 출력이 실행 순서에 따라 달라진다 ("Target directory ... already exists").
        for p in list(repo.parent.iterdir()):
            if p.name != "repo":
                shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
        if not self.recipe.get("repo"):
            for p in list(repo.iterdir()):
                shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
        else:
            self._run([self.git, "checkout", "--quiet", "--", "."], repo, env)
            self._run([self.git, "clean", "-fdxq"], repo, env)
        if self.recipe.get("repo"):
            self._fix_mtimes(repo, env)

    def _unlink(self, repo: Path) -> None:
        """레포를 되돌리거나 지우기 전에 링크 자체만 뗀다. git clean이나 rmtree가 링크를 따라가
        캐시(node_modules 등)를 지우는 일을 막는다."""
        for link in self.recipe.get("links", []):
            p = repo / link["path"]
            if p.is_symlink():
                p.unlink()
            elif os.name == "nt" and p.exists() and os.path.isjunction(p):
                os.rmdir(p)  # 정션은 rmdir로 링크만 지운다 (대상 폴더는 그대로)

    def _link(self, repo: Path, spec) -> None:
        """캐시의 결과물(예: node_modules)을 레포에 연결한다. `npm ci`처럼 그 폴더를 지우는 샘플은
        `links: false`로 끈다 (연결된 캐시가 지워지지 않도록)."""
        if spec.get("links", True) is False:
            return
        for link in self.recipe.get("links", []):
            target = self._resolve(link["target"], repo=repo)
            if not Path(target).exists():
                raise RecipeError(f"link target {target} missing; run `sob corpus fetch` first")
            try:
                os.symlink(target, repo / link["path"], target_is_directory=Path(target).is_dir())
            except OSError:
                # Windows는 관리자 권한 없이 심볼릭 링크를 못 만든다. 디렉터리는 정션으로 대신한다
                # (공식 수집은 Docker/Linux 안이라 이 경로를 쓰지 않는다. 호스트 테스트용).
                if os.name != "nt" or not Path(target).is_dir():
                    raise
                import _winapi

                _winapi.CreateJunction(str(Path(target).resolve()), str(repo / link["path"]))

    # --- kind별 수집 ---------------------------------------------------------

    def _resolve(self, arg: str, *, repo: Path | None = None, tmp: Path | None = None,
                 out: Path | None = None, cache_root: Path | None = None) -> str:
        arg = str(arg)
        if arg == "python":
            return sys.executable
        cache_root = cache_root or self._cache_root
        for key, val in (("{repo}", repo), ("{tmp}", tmp), ("{out}", out)):
            if key in arg:
                if val is None:
                    raise RecipeError(f"placeholder {key} not available here")
                arg = arg.replace(key, str(val))
        for m in re.findall(r"\{prefetch:([\w.-]+)\}", arg):
            if cache_root is None:
                raise RecipeError("prefetch placeholder needs a repo cache (run fetch first)")
            p = self.prefetch_root(cache_root) / m
            if not (p / ".sob-prefetch").is_file():
                raise RecipeError(f"prefetch {m!r} missing; run `sob corpus fetch` first")
            arg = arg.replace("{prefetch:" + m + "}", str(p))
        return arg

    def _apply_mutations(self, repo: Path, spec) -> list[dict] | dict | None:
        muts = spec.get("mutation")
        if not muts:
            return None
        if isinstance(muts, dict):
            return self._mutate(repo, spec)
        notes = [self._mutate(repo, {"id": spec["id"], "mutation": m}) for m in muts]
        return notes

    def _command(self, spec, repo: Path, env: dict[str, str], tmp: Path) -> tuple[list[str], dict[str, str]]:
        """샘플의 명령과 환경. 원본 실행과 도구 실행(픽스처 방식)이 똑같이 쓴다."""
        kind = spec["kind"]
        args = [str(a) for a in spec.get("args", [])]
        if self.needs_clock(spec):
            env = {**env, **getattr(self, "_clock_env", {})}
        if kind == "pytest":
            env = dict(env, SOB_PYTEST_FACTS=str(tmp / f"{spec['id']}.pytest-facts.json"))
            if spec.get("pythonpath"):
                env["PYTHONPATH"] = os.pathsep.join(
                    [*(str(repo / p) for p in spec["pythonpath"]), PACKAGE_ROOT])
            return [sys.executable, "-m", "pytest", "-p", "squeeze_or_break.corpus.pytest_facts",
                    "-p", "no:cacheprovider", *args], env
        if kind == "command":
            env = {**env, **{k: str(v) for k, v in spec.get("env", {}).items()}}
            return [self._resolve(a, repo=repo, tmp=tmp) for a in spec["run"]], env
        sub = {"git-log": "log", "git-show": "show", "git-diff": "diff"}[kind]
        return [self.git, sub, *args], env

    def _finish_output(self, raw: bytes, kind: str, scrub: Scrubber) -> str:
        """수집한 바이트를 저장할 텍스트로: 디코드 → 자리표시자 치환 → 실행마다 바뀌는 값 고정."""
        text = scrub(raw.decode("utf-8", errors="replace"))
        if kind == "pytest":
            text = scrub_pytest_duration(text)
        return scrub_object_addresses(scrub_tool_durations(text))

    def _collect_one(self, spec, repo, env, scrub: Scrubber, tmp: Path) -> Sample:
        kind = spec["kind"]
        args = [str(a) for a in spec.get("args", [])]
        facts: list[Fact]
        mutation_note = self._apply_mutations(repo, spec) if kind in ("pytest", "command") else None
        self._link(repo, spec)
        cmd, env = self._command(spec, repo, env, tmp)
        proc = self._run(cmd, repo, env, check=kind not in ("pytest", "command"))
        if kind == "command":
            want = spec.get("exit", "any")
            if (want == "zero" and proc.returncode != 0) or (want == "nonzero" and proc.returncode == 0):
                raise RecipeError(f"{spec['id']}: exit {proc.returncode}, recipe expects {want}: "
                                  + proc.stdout.decode("utf-8", errors="replace")[-800:])
            from .extractors import extract

            facts = extract(
                spec.get("facts", []),
                run=lambda c: self._run(c, repo, env, check=False).stdout,
                resolve=lambda a: self._resolve(a, repo=repo, tmp=tmp),
                repo=repo)
        elif kind == "pytest":
            facts = self._pytest_facts(Path(env["SOB_PYTEST_FACTS"]), repo)
        elif kind == "git-log":
            facts = self._git_log_facts(repo, env, args)
        elif kind == "git-show":
            facts = self._git_show_facts(repo, env, args)
        else:  # git-diff
            facts = self._git_diff_facts(repo, env, args)

        output = self._finish_output(proc.stdout, kind, scrub)
        # 정답에도 원문과 똑같은 치환 단계를 적용한다 (자리표시자, 시간, 메모리 주소)
        facts = [Fact(f.id, f.kind, self._finish_output(f.value.encode("utf-8"), kind, scrub),
                      f.match, f.required) for f in facts]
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
            "repo": self.recipe.get("repo"),
            "commit": self.recipe.get("commit"),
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
            "clock": ({"faketime": self.clock_value, "lib": "libfaketime", "rule": "pinned commit time + 1 day",
                       "applies_to": "git and ls commands"}
                      if getattr(self, "clock_value", None) and self.needs_clock(spec) else None),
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


_TOOL_DURATION = re.compile(
    r"^(?P<head>(?:added|removed|changed|up to date|audited)\b.*?\bin )\d+(?:\.\d+)?(?:ms|s|m)\b", re.MULTILINE)


_OBJECT_ADDR = re.compile(r"\b(object at |at )0x[0-9a-fA-F]{6,16}\b")


_TRUNCATED_ADDR = re.compile(r"(\.\.\.0?)x[0-9a-fA-F]{6,16}\b")  # pytest가 잘라 찍은 repr: "<toolz.tests....x78296a12b200>"


def scrub_object_addresses(text: str) -> str:
    """파이썬 repr의 메모리 주소("<X object at 0x7988e6c80c30>")는 ASLR 때문에 실행마다 바뀐다 → <ADDR>.
    pytest가 긴 repr을 가운데에서 자른 형태("....x78296a12b200")도 같이 바꾼다."""
    text = _OBJECT_ADDR.sub(lambda m: m.group(1) + "<ADDR>", text)
    return _TRUNCATED_ADDR.sub(lambda m: m.group(1) + "<ADDR>", text)


_NPM_LOG_NAME = re.compile(r"(_logs/)\d{4}-\d{2}-\d{2}T\d{2}_\d{2}_\d{2}_\d+Z(-debug-\d+\.log)")


def scrub_tool_durations(text: str) -> str:
    """실행마다 바뀌는 값을 <TIME>으로: npm 요약 줄의 경과 시간("added 120 packages in 2s"),
    npm 디버그 로그 파일 이름의 시각("_logs/2026-11-29T16_18_31_666Z-debug-0.log")."""
    text = _TOOL_DURATION.sub(lambda m: m.group("head") + "<TIME>", text)
    # 밀리초 경과 시간("429ms")도 실행마다 바뀐다. 원본·도구 출력 모두에 같은 규칙 (커밋된 원본 샘플에는 없다)
    text = _MILLIS.sub("<TIME>", text)
    return _NPM_LOG_NAME.sub(lambda m: m.group(1) + "<TIME>" + m.group(2), text)


_MILLIS = re.compile(r"(?<![\w.])\d+(?:\.\d+)?ms\b")


_PYTEST_PLAIN_SUMMARY = re.compile(
    r"^(?P<title>\d+ (?:failed|passed|errors?|skipped|xfailed|xpassed|deselected|warnings?)\b"
    r"[^=\n]*?\bin )\d+(?:\.\d+)?s(?: \(\d+:\d{2}:\d{2}\))?(?P<rest>[^=\n]*)$")


_SUMMARY_WORDS = re.compile(r"\b\d+ (?:passed|failed|errors?|skipped|xfailed|xpassed|warnings?)\b")
_ANY_DURATION = re.compile(r"\bin \d+(?:\.\d+)?s(?: \(\d+:\d{2}:\d{2}\))?(?![\w.])")


def scrub_pytest_duration(text: str, width: int = int(FIXED_ENV["COLUMNS"])) -> str:
    """pytest 요약 줄의 경과 시간("in 4.25s", "in 65.33s (0:01:05)")을 <TIME>으로 바꾼다.

    pytest는 요약 줄을 '='로 가운데 정렬하므로, 시간 글자 수에 따라 '=' 개수가 달라진다.
    그래서 pytest와 같은 규칙(_pytest/_io/terminalwriter.py의 sep)으로 줄을 다시 맞춘다.
    """
    out = []
    for line in text.split("\n"):
        plain = _PYTEST_PLAIN_SUMMARY.match(line)  # -q 출력: '=' 장식 없는 한 줄 요약
        if plain:
            out.append(f"{plain.group('title')}<TIME>{plain.group('rest')}")
            continue
        m = _PYTEST_SUMMARY.match(line)
        if m and ("passed" in line or "failed" in line or "error" in line or "skipped" in line):
            title = f"{m.group('title')}<TIME>{m.group('rest')}"
            n = max((width - len(title) - 2) // 2, 1)
            fill = "=" * n
            line = f"{fill} {title} {fill}"
            if len(line) + 1 <= width:
                line += "="
        elif _SUMMARY_WORDS.search(line):
            # 다른 형식의 요약 줄(예: 도구가 다시 쓴 "Pytest: 3 passed, 1 failed in 0.24s")도 같은 규칙으로.
            # 원본과 도구 출력에 똑같이 적용한다 (커밋된 원본 샘플에는 해당 줄이 없다).
            line = _ANY_DURATION.sub("in <TIME>", line)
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
