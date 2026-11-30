"""Collect corpus samples by running recipe commands on public repositories.

Recipe (corpus/recipes/<id>.yaml)
    id, repo, commit, license
    samples:
      - id, kind (pytest | git-log | git-show | git-diff), category
        mutation: {file, find, replace, why}   # pytest: inject a deterministic bug to produce a failure log
        args: [...]                            # command arguments (appended to the kind's base command)

Sample (corpus/samples/<sample_id>/)
    output.txt  # the verbose output an agent would see (placeholders substituted, LF)
    facts.json  # information that must survive (taken from a structured side channel, same substitutions)
    meta.json   # source, license, command, versions, sha256

Collection itself can vary with the network and the machine. So the collected output is committed as a snapshot,
and measurement always uses that snapshot (the goal: same input -> same result on any machine; verified so far by collecting twice on one machine).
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
CLOCKED_PROGRAMS = ("ls", "git")  # programs whose output depends on "now" (run under the fixed clock)
PACKAGE_ROOT = str(Path(__file__).resolve().parents[2])  # folder that contains the squeeze_or_break package
MAX_OUTPUT_BYTES = 400_000  # narrow the recipe if larger (keeps token-count requests and repo size manageable)

# Environment that pins the output format. Global git config is disabled too, so user settings (name, colors) never leak in.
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
    # npm: the update notifier uses the network and varies per run. All other npm output keeps its defaults.
    "NPM_CONFIG_UPDATE_NOTIFIER": "false",
}
OS_ENV = ("PATH", "PATHEXT", "SYSTEMROOT", "SystemRoot", "WINDIR", "COMSPEC", "TEMP", "TMP",
          "HOME", "USERPROFILE")


FAKETIME_LIB = "/usr/lib/x86_64-linux-gnu/faketime/libfaketime.so.1"
CLOCK_OFFSET_S = 86400  # fixed clock = pinned commit time + 1 day
REPOLESS_CLOCK = "2026-11-30 00:00:00"  # default fixed time for recipes without a repository (UTC)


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
        # Put this package's location on the path so pytest can find the fact plugin (squeeze_or_break.corpus.pytest_facts).
        # (Works the same for an installed venv and for a container with the source mounted.)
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
        """Do everything that needs the network: bare clone of the repo + the recipe's prefetch steps.

        prefetch: package downloads etc. (e.g. pip download, npm ci). Results stay in the cache; collect uses them offline.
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
            for keep in pf.get("keep", []):  # move artifacts created inside the repo (e.g. node_modules) to the cache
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
        """Compare the downloaded files (name, sha256) with the lock. Create the lock the first time; stop if they differ.

        Dependency versions can change depending on when they are downloaded. With a lock only the same files are accepted.
        Large artifacts already pinned by package-lock.json (such as node_modules) are excluded with `lock: false`.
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
            repo.mkdir(parents=True)  # recipe without a repository (e.g. pip install): empty working folder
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
                # To record that collection ran without a network, the network must actually be off (fail-closed)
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
        """Fixed time (UTC) that recipe commands see: pinned commit time + 1 day, or the recipe's `clock` / default without a repo.

        Keeps git relative dates ("4 weeks ago") and the ls -l date format (year instead of time after 6 months) independent
        of the collection/measurement date. The raw run and the tool run see the same clock.
        """
        if self.recipe.get("repo"):
            ts = int(self._run([self.git, "show", "-s", "--format=%ct", self.recipe["commit"]], repo,
                               self.env()).stdout.decode().strip()) + CLOCK_OFFSET_S
            return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        return str(self.recipe.get("clock", REPOLESS_CLOCK))

    def _clocked(self, env: dict[str, str], repo: Path) -> dict[str, str]:
        """Prepare the fixed clock (env is returned unchanged). _command applies it only to commands that need it.

        In Docker collection/measurement libfaketime must be present (stop otherwise). On the host (tests), if it is
        missing, the clock is not fixed and meta.clock stays null.
        """
        self.clock_value = None
        self._clock_env: dict[str, str] = {}
        if not Path(FAKETIME_LIB).is_file():
            if os.environ.get("SOB_COLLECTOR_RUNTIME") == "docker":
                raise RecipeError(f"{FAKETIME_LIB} missing in the image; rebuild sob-runtime")
            return env
        self.clock_value = self.clock(repo)
        # Frozen clock (the monotonic clock is untouched). Only git and ls get it, never programs that use sleeps or time limits (pytest etc.).
        # With it applied to pytest too, the more-itertools pytest samples did not finish (frozen and running clock):
        # evidence/clock-scope/result.json.
        self._clock_env = {"LD_PRELOAD": FAKETIME_LIB, "FAKETIME": self.clock_value,
                           "FAKETIME_DONT_FAKE_MONOTONIC": "1"}
        return env

    def needs_clock(self, spec) -> bool:
        """Commands whose output depends on "now": git (relative dates, %ar), ls (date format with a 6-month cutoff)."""
        if spec["kind"] in GIT_KINDS:
            return True
        return spec["kind"] == "command" and Path(str(spec["run"][0])).name in CLOCKED_PROGRAMS

    def agent_command(self, cmd: list[str]) -> list[str]:
        """The command as an agent types it in a shell: absolute executable paths become names (python, git).

        Hook-based tools rewrite the command string the agent typed. No tool recognizes an absolute path, so the name
        written in the recipe is passed. The result is the same (the first PATH entry in env is this Python's folder).
        """
        if not cmd:
            return cmd
        head = {sys.executable: "python", self.git: "git"}.get(cmd[0], cmd[0])
        return [head, *cmd[1:]]

    def collect_pair(self, sample_id: str, wrap, repo_cache: Path | None = None,
                     tool_env: dict[str, str] | None = None, recover=None) -> tuple[Sample, str, int]:
        """Fixture method: run the raw command and the tool-wrapped command in the same fixture.

        Returns: (sample built from the raw run, including facts; tool output with the same substitutions; tool exit code).
        Both runs reset the repo first and use the same mutation, command and environment. The tool only steps in through
        wrap(agent_command(cmd)). tool_env is extra environment for the tool run only (e.g. telemetry off, tool state folder).

        If recover(out, env) is given, the tool's recovery mechanism runs while the fixture still exists. The recovered text
        gets the same substitutions and is stored in `self.recovered = (pointer list, text list)`.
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
        """Set file mtimes to the pinned commit time, not the clone time (so ls -l output is the same on every collection)."""
        ts = int(self._run([self.git, "show", "-s", "--format=%ct", "HEAD"], repo, env).stdout.decode().strip())
        for root, dirs, files in os.walk(repo, topdown=False):
            if ".git" in Path(root).relative_to(repo).parts[:1]:
                continue
            for n in files + dirs:
                p = Path(root) / n
                if ".git" in p.relative_to(repo).parts[:1]:
                    continue
                if p.is_symlink():
                    # the link's own time (ls -l prints the link's time). The target is not followed.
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
        # Also clear the scratch space outside the repo ({tmp}: e.g. pip --target {tmp}/site, --report {tmp}/report.json).
        # Otherwise results of the previous sample remain and the output depends on run order ("Target directory ... already exists").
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
        """Detach links before resetting or deleting the repo, so git clean or rmtree never follows a link
        and deletes the cache (node_modules etc.)."""
        for link in self.recipe.get("links", []):
            p = repo / link["path"]
            if p.is_symlink():
                p.unlink()
            elif os.name == "nt" and p.exists() and os.path.isjunction(p):
                os.rmdir(p)  # rmdir removes only the junction (the target folder stays)

    def _link(self, repo: Path, spec) -> None:
        """Link cached artifacts (e.g. node_modules) into the repo. Samples that delete that folder, like `npm ci`,
        turn this off with `links: false` (so the linked cache is not deleted)."""
        if spec.get("links", True) is False:
            return
        for link in self.recipe.get("links", []):
            target = self._resolve(link["target"], repo=repo)
            if not Path(target).exists():
                raise RecipeError(f"link target {target} missing; run `sob corpus fetch` first")
            try:
                os.symlink(target, repo / link["path"], target_is_directory=Path(target).is_dir())
            except OSError:
                # Windows cannot create symlinks without admin rights. Use a junction for directories instead
                # (official collection runs in Docker/Linux and never takes this path; it is for host tests).
                if os.name != "nt" or not Path(target).is_dir():
                    raise
                import _winapi

                _winapi.CreateJunction(str(Path(target).resolve()), str(repo / link["path"]))

    # --- collection per kind ----------------------------------------------------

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
        """The sample's command and environment. The raw run and the tool run (fixture method) use exactly the same."""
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
        """Turn collected bytes into the stored text: decode -> placeholder substitution -> pin values that vary per run."""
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
        # Facts get exactly the same substitution steps as the output (placeholders, times, memory addresses)
        facts = [Fact(f.id, f.kind, self._finish_output(f.value.encode("utf-8"), kind, scrub),
                      f.match, f.required) for f in facts]
        if len(output.encode("utf-8")) > MAX_OUTPUT_BYTES:
            raise RecipeError(f"{spec['id']}: output {len(output)} bytes > {MAX_OUTPUT_BYTES}")
        if not [f for f in facts if f.required]:
            raise RecipeError(f"{spec['id']}: no required facts extracted")
        # Every fact must appear in the (substituted) output. If not, the extraction rule is wrong, so stop.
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
                # docker: collected inside the pinned image (corpus/docker). host: collected directly on this machine
                "runtime": os.environ.get("SOB_COLLECTOR_RUNTIME", "host"),
            },
            # image identity (passed by the host) and tool versions recorded inside the image
            "image": json.loads(os.environ["SOB_IMAGE_JSON"]) if os.environ.get("SOB_IMAGE_JSON") else None,
            "tools": _image_versions(),
            # network only in the fetch step that downloads repos. Command execution (collect) must be offline.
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
        # The corpus is collected on Docker (Linux) only. Anything else is marked for re-collection.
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
            # Use the location of the exception if it is inside the repo; otherwise (stdlib etc.) the last repo location in the traceback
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
        # the first meaningful added line in each file (what changed)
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


_TRUNCATED_ADDR = re.compile(r"(\.\.\.0?)x[0-9a-fA-F]{6,16}\b")  # repr truncated by pytest: "<toolz.tests....x78296a12b200>"


def scrub_object_addresses(text: str) -> str:
    """Memory addresses in Python reprs ("<X object at 0x7988e6c80c30>") change per run because of ASLR -> <ADDR>.
    Also replaces the form pytest produces when it cuts a long repr in the middle ("....x78296a12b200")."""
    text = _OBJECT_ADDR.sub(lambda m: m.group(1) + "<ADDR>", text)
    return _TRUNCATED_ADDR.sub(lambda m: m.group(1) + "<ADDR>", text)


_NPM_LOG_NAME = re.compile(r"(_logs/)\d{4}-\d{2}-\d{2}T\d{2}_\d{2}_\d{2}_\d+Z(-debug-\d+\.log)")


def scrub_tool_durations(text: str) -> str:
    """Replace values that change per run with <TIME>: elapsed time in npm summary lines ("added 120 packages in 2s"),
    the timestamp in npm debug-log file names ("_logs/2026-11-29T16_18_31_666Z-debug-0.log")."""
    text = _TOOL_DURATION.sub(lambda m: m.group("head") + "<TIME>", text)
    # Elapsed milliseconds ("429ms") also change per run. Same rule for raw and tool output (absent from committed raw samples)
    text = _MILLIS.sub("<TIME>", text)
    return _NPM_LOG_NAME.sub(lambda m: m.group(1) + "<TIME>" + m.group(2), text)


_MILLIS = re.compile(r"(?<![\w.])\d+(?:\.\d+)?ms\b")


_PYTEST_PLAIN_SUMMARY = re.compile(
    r"^(?P<title>\d+ (?:failed|passed|errors?|skipped|xfailed|xpassed|deselected|warnings?)\b"
    r"[^=\n]*?\bin )\d+(?:\.\d+)?s(?: \(\d+:\d{2}:\d{2}\))?(?P<rest>[^=\n]*)$")


_SUMMARY_WORDS = re.compile(r"\b\d+ (?:passed|failed|errors?|skipped|xfailed|xpassed|warnings?)\b")
_ANY_DURATION = re.compile(r"\bin \d+(?:\.\d+)?s(?: \(\d+:\d{2}:\d{2}\))?(?![\w.])")


def scrub_pytest_duration(text: str, width: int = int(FIXED_ENV["COLUMNS"])) -> str:
    """Replace the elapsed time in pytest summary lines ("in 4.25s", "in 65.33s (0:01:05)") with <TIME>.

    pytest centers the summary line with '=', so the number of '=' depends on the length of the time.
    So the line is re-centered with the same rule as pytest (sep in _pytest/_io/terminalwriter.py).
    """
    out = []
    for line in text.split("\n"):
        plain = _PYTEST_PLAIN_SUMMARY.match(line)  # -q output: a one-line summary without '=' decoration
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
            # Summary lines in other formats (e.g. rewritten by a tool: "Pytest: 3 passed, 1 failed in 0.24s") get the same rule.
            # Applied identically to raw and tool output (no committed raw sample has such a line).
            line = _ANY_DURATION.sub("in <TIME>", line)
        out.append(line)
    return "\n".join(out)


def _image_versions() -> dict | None:
    from ..containers import image_versions

    return image_versions()


def _interfaces() -> list[str] | None:
    if os.environ.get("SOB_COLLECTOR_RUNTIME") != "docker":
        return None  # meaningless for host collection
    from ..containers import observed_interfaces

    return observed_interfaces()


def _pytest_version() -> str | None:
    try:
        import pytest

        return pytest.__version__
    except ImportError:
        return None
