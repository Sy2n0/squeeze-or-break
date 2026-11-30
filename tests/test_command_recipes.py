"""The `command` kind, fact extractors, prefetch (network step) and locks, links, pinned file times."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from squeeze_or_break.corpus import Collector, RecipeError, load_recipe
from squeeze_or_break.corpus.collect import scrub_tool_durations
from squeeze_or_break.corpus.extractors import extract
from squeeze_or_break.corpus.facts import Fact, canonical_package, fact_found

PY = sys.executable


# --- matching rules ---------------------------------------------------------------


def test_package_match_uses_pep503_names():
    f = Fact("p", "package", "Sphinx-8.1.3", "package")
    assert fact_found(f, "Successfully installed Jinja2-3.1.6 sphinx-8.1.3 urllib3-2.8.0")
    g = Fact("p", "package", "charset-normalizer-3.5.3", "package")
    assert fact_found(g, "Successfully installed charset_normalizer-3.5.3")
    assert not fact_found(f, "Successfully installed sphinx-8.1.2")
    assert not fact_found(f, "installed sphinxcontrib-8.1.3")
    assert canonical_package("Zope.Interface-7.0") == "zope-interface-7.0"


def test_npm_duration_scrub():
    text = "added 312 packages, and audited 313 packages in 3s\nup to date in 845ms\nother in 2s\n"
    out = scrub_tool_durations(text)
    assert "in <TIME>" in out.splitlines()[0] and "in <TIME>" in out.splitlines()[1]
    assert out.splitlines()[2] == "other in 2s"


# --- extractors -------------------------------------------------------------------


def _runner(outputs):
    return lambda cmd: outputs[cmd[0]]


def test_extractors(tmp_path):
    (tmp_path / "report.json").write_text(json.dumps({"install": [
        {"metadata": {"name": "Sphinx", "version": "8.1.3"}},
        {"metadata": {"name": "Jinja2", "version": "3.1.6"}}]}), encoding="utf-8")
    eslint = json.dumps([{"filePath": str(tmp_path / "lib" / "a.js"), "messages": [
        {"ruleId": "no-unused-vars", "message": "'x' is assigned a value but never used.\nmore"}]},
        {"filePath": str(tmp_path / "lib" / "ok.js"), "messages": []}])
    tsc = ("src/v4.ts(12,3): error TS2322: Type 'number' is not assignable to type 'string'.\n"
           "Found 1 error.\n")
    npm_ls = json.dumps({"dependencies": {"eslint": {"version": "10.0.2"}, "tsd": {"version": "0.33.0"}}})
    outputs = {"eslint": eslint.encode(), "tsc": tsc.encode(), "npm": npm_ls.encode(),
               "find": b"./a.py\0./tests/test_a.py\0./README.md\0",
               "grep": b"src/x.py:10:    def route(self):\nsrc/x.py:20:    def other():\n"}
    specs = [
        {"type": "pip-report", "path": "{tmp}/report.json"},
        {"type": "eslint-json", "run": ["eslint", "--format", "json", "."]},
        {"type": "tsc", "run": ["tsc", "--pretty", "false"]},
        {"type": "npm-ls-json", "run": ["npm", "ls", "--json"]},
        {"type": "lines", "kind": "path", "sep": "nul", "run": ["find"], "select": r"test_"},
        {"type": "lines", "kind": "location", "run": ["grep"], "select": r"def route", "capture": r"^([^:]+:\d+):"},
        {"type": "declared", "values": ["ResolutionImpossible", {"kind": "conflict", "value": "x depends on y"}]},
    ]
    facts = extract(specs, run=_runner(outputs), resolve=lambda a: a.replace("{tmp}", str(tmp_path)),
                    repo=tmp_path)
    got = {(f.kind, f.value, f.match) for f in facts}
    assert ("package", "Sphinx-8.1.3", "package") in got
    assert ("file", "lib/a.js", "substring") in got and ("rule", "no-unused-vars", "substring") in got
    # eslint stylish drops the trailing period, so the fact has none either
    assert ("error", "'x' is assigned a value but never used", "substring") in got
    assert not any(v == "lib/ok.js" for _, v, _ in got)  # files without problems are not facts
    assert ("location", "src/v4.ts(12,3)", "substring") in got and ("error_code", "TS2322", "substring") in got
    assert ("package", "eslint@10.0.2", "substring") in got
    assert ("path", "./tests/test_a.py", "substring") in got and not any(v == "./a.py" for _, v, _ in got)
    assert ("location", "src/x.py:10", "substring") in got
    assert ("declared", "ResolutionImpossible", "substring") in got and ("conflict", "x depends on y", "substring") in got


# --- recipe end to end ------------------------------------------------------------


def _git_repo(tmp_path):
    repo = tmp_path / "origin"
    (repo / "src").mkdir(parents=True)
    (repo / "src" / "a.py").write_text("def route():\n    pass\n", encoding="utf-8")
    (repo / "src" / "test_a.py").write_text("x = 1\n", encoding="utf-8")
    env = dict(os.environ, GIT_AUTHOR_NAME="P Q", GIT_AUTHOR_EMAIL="p@example.org", GIT_COMMITTER_NAME="P Q",
               GIT_COMMITTER_EMAIL="p@example.org", GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_COMMITTER_DATE="2026-01-02T03:04:05Z", GIT_AUTHOR_DATE="2026-01-02T03:04:05Z")
    for a in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "init"]):
        subprocess.run(["git", *a], cwd=repo, env=env, check=True, capture_output=True)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    return repo, head


def _write_recipe(tmp_path, recipe):
    p = tmp_path / "recipes" / f"{recipe['id']}.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(recipe), encoding="utf-8")
    return p


LIST_PY = "import os,sys; print('\\n'.join(sorted(os.listdir(sys.argv[1]))))"
STAT_PY = "import os,sys; print(int(os.stat(sys.argv[1]).st_mtime))"


def test_command_sample_with_prefetch_link_and_fixed_mtime(tmp_path):
    repo, head = _git_repo(tmp_path)
    recipe = {
        "id": "cmd", "repo": str(repo), "commit": head, "license": "MIT",
        "prefetch": [{"id": "deps", "lock": False,
                      "run": [PY, "-c", "import os,sys; os.makedirs(sys.argv[1]+'/lib'); "
                              "open(sys.argv[1]+'/lib/dep.txt','w').write('dep')", "{out}"]}],
        "links": [{"path": "vendor", "target": "{prefetch:deps}/lib"}],
        "samples": [
            {"id": "cmd-ls", "kind": "command", "category": "ls", "exit": "zero",
             "run": [PY, "-c", LIST_PY, "."],
             "facts": [{"type": "lines", "kind": "entry", "run": [PY, "-c", LIST_PY, "."], "select": "^(src|vendor)$"}]},
            {"id": "cmd-mtime", "kind": "command", "category": "ls", "exit": "zero",
             "run": [PY, "-c", STAT_PY, "src/a.py"],
             "facts": [{"type": "declared", "values": ["1767323045"]}]},
            {"id": "cmd-nolink", "kind": "command", "category": "ls", "exit": "zero", "links": False,
             "run": [PY, "-c", LIST_PY, "."],
             "facts": [{"type": "declared", "values": ["src"]}]},
        ],
    }
    path = _write_recipe(tmp_path, recipe)
    c = Collector(load_recipe(path), recipe_path=path)
    cache = tmp_path / "cache" / "repos"
    c.fetch(cache)
    got = {s.sample_id: s for s in Collector(load_recipe(path), recipe_path=path).collect(repo_cache=cache)}
    assert "vendor" in got["cmd-ls"].output  # the prefetch result shows up through the link
    assert "vendor" not in got["cmd-nolink"].output  # links: false
    assert got["cmd-mtime"].output.strip() == "1767323045"  # pinned to the commit time (2026-01-02T03:04:05Z)


def test_missing_prefetch_is_an_error_not_a_download(tmp_path):
    repo, head = _git_repo(tmp_path)
    recipe = {"id": "cmd2", "repo": str(repo), "commit": head, "license": "MIT",
              "prefetch": [{"id": "deps", "run": [PY, "-c", "pass"]}],
              "samples": [{"id": "s", "kind": "command", "run": [PY, "-c", "print(1)", "{prefetch:deps}"],
                           "facts": [{"type": "declared", "values": ["1"]}]}]}
    path = _write_recipe(tmp_path, recipe)
    cache = tmp_path / "cache" / "repos"
    Collector(load_recipe(path))._fetch_repo(cache, Collector(load_recipe(path)).env())  # repo only, no prefetch
    with pytest.raises(RecipeError, match="run `sob corpus fetch` first"):
        Collector(load_recipe(path), recipe_path=path).collect(repo_cache=cache)


def test_prefetch_lock_detects_drift(tmp_path):
    recipe = {"id": "nolock", "license": "MIT",
              "prefetch": [{"id": "dl", "run": [PY, "-c",
                                                "import sys; open(sys.argv[1]+'/pkg-1.0.whl','w').write(sys.argv[2])",
                                                "{out}", "v1"]}],
              "samples": [{"id": "s", "kind": "command", "run": [PY, "-c", "print('ok')"],
                           "facts": [{"type": "declared", "values": ["ok"]}]}]}
    path = _write_recipe(tmp_path, recipe)
    cache = tmp_path / "cache" / "repos"
    Collector(load_recipe(path), recipe_path=path).fetch(cache)
    lock = tmp_path / "recipes" / "locks" / "nolock.dl.json"
    assert json.loads(lock.read_text())["files"].keys() == {"pkg-1.0.whl"}
    # the same content passes; changed content (downloaded at a different time) stops
    Collector(load_recipe(path), recipe_path=path).fetch(cache)
    recipe["prefetch"][0]["run"][-1] = "v2"
    path = _write_recipe(tmp_path, recipe)
    with pytest.raises(RecipeError, match="differs from"):
        Collector(load_recipe(path), recipe_path=path).fetch(cache)


def test_repo_less_recipe_and_exit_expectation(tmp_path):
    recipe = {"id": "plain", "license": "MIT", "samples": [
        {"id": "ok", "kind": "command", "exit": "nonzero", "run": [PY, "-c", "print('boom'); raise SystemExit(3)"],
         "facts": [{"type": "declared", "values": ["boom"]}]},
        {"id": "bad", "kind": "command", "exit": "zero", "run": [PY, "-c", "raise SystemExit(1)"],
         "facts": [{"type": "declared", "values": ["x"]}]}]}
    path = _write_recipe(tmp_path, recipe)
    [s] = Collector(load_recipe(path)).collect({"ok"})
    assert s.meta["repo"] is None and s.meta["commit"] is None and s.meta["exit_code"] == 3
    with pytest.raises(RecipeError, match="expects zero"):
        Collector(load_recipe(path)).collect({"bad"})


def test_git_samples_need_a_repo(tmp_path):
    path = _write_recipe(tmp_path, {"id": "x", "license": "MIT",
                                    "samples": [{"id": "g", "kind": "git-log", "args": ["-n", "1"]}]})
    with pytest.raises(RecipeError, match="need a repo"):
        load_recipe(path)


def test_reset_never_deletes_the_linked_cache(tmp_path):
    repo, head = _git_repo(tmp_path)
    recipe = {"id": "safe", "repo": str(repo), "commit": head, "license": "MIT",
              "prefetch": [{"id": "deps", "lock": False,
                            "run": [PY, "-c", "import os,sys; os.makedirs(sys.argv[1]+'/nm/pkg'); "
                                    "open(sys.argv[1]+'/nm/pkg/index.js','w').write('x')", "{out}"]}],
              "links": [{"path": "node_modules", "target": "{prefetch:deps}/nm"}],
              "samples": [{"id": f"s{i}", "kind": "command", "run": [PY, "-c", LIST_PY, "node_modules"],
                           "facts": [{"type": "declared", "values": ["pkg"]}]} for i in range(3)]}
    path = _write_recipe(tmp_path, recipe)
    cache = tmp_path / "cache" / "repos"
    Collector(load_recipe(path), recipe_path=path).fetch(cache)
    Collector(load_recipe(path), recipe_path=path).collect(repo_cache=cache)  # reset runs for every sample
    assert (tmp_path / "cache" / "prefetch" / "safe" / "deps" / "nm" / "pkg" / "index.js").is_file()


def test_object_addresses_and_npm_log_names_are_fixed():
    from squeeze_or_break.corpus.collect import scrub_object_addresses, scrub_tool_durations

    a = "self = <toolz.tests.TestDict object at 0x7988e6c80c30>\n<function f at 0x7f00aa11bb22>"
    b = "self = <toolz.tests.TestDict object at 0x7cec8a23ce90>\n<function f at 0x7f11cc33dd44>"
    assert scrub_object_addresses(a) == scrub_object_addresses(b)
    assert "object at <ADDR>" in scrub_object_addresses(a) and "at <ADDR>>" in scrub_object_addresses(a)
    assert scrub_object_addresses("commit abc123def at 0x1") == "commit abc123def at 0x1"  # short values stay
    t1 = "E       assert <toolz.tests....x78296a12b200> == <toolz.tests....x78296a12bc50>"
    t2 = "E       assert <toolz.tests....x7d3f800a3200> == <toolz.tests....x7d3f800a3c50>"
    assert scrub_object_addresses(t1) == scrub_object_addresses(t2)  # repr truncated by pytest
    log = "A complete log of this run can be found in: <CACHE>/npm-cache/_logs/2026-11-29T16_18_31_666Z-debug-0.log"
    assert "_logs/<TIME>-debug-0.log" in scrub_tool_durations(log)


@pytest.mark.skipif(os.name == "nt", reason="symlink mtimes need lutimes (Linux collection runs in Docker)")
def test_symlink_mtime_is_fixed_too(tmp_path):
    repo, head = _git_repo(tmp_path)
    os.symlink("a.py", repo / "src" / "link.py")
    env = dict(os.environ, GIT_AUTHOR_NAME="P Q", GIT_AUTHOR_EMAIL="p@example.org", GIT_COMMITTER_NAME="P Q",
               GIT_COMMITTER_EMAIL="p@example.org", GIT_CONFIG_GLOBAL=os.devnull,
               GIT_COMMITTER_DATE="2026-01-02T03:04:05Z", GIT_AUTHOR_DATE="2026-01-02T03:04:05Z")
    for a in (["add", "-A"], ["commit", "-q", "-m", "link"]):
        subprocess.run(["git", *a], cwd=repo, env=env, check=True, capture_output=True)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    stat = "import os,sys; print(int(os.lstat(sys.argv[1]).st_mtime))"
    path = _write_recipe(tmp_path, {"id": "lnk", "repo": str(repo), "commit": head, "license": "MIT", "samples": [
        {"id": "s", "kind": "command", "run": [PY, "-c", stat, "src/link.py"],
         "facts": [{"type": "declared", "values": ["1767323045"]}]}]})
    [s] = Collector(load_recipe(path)).collect()
    assert s.output.strip() == "1767323045"


def test_scratch_outside_repo_is_cleared_between_samples(tmp_path):
    """Results of the previous sample left in {tmp} do not leak into the next sample's output (e.g. pip --target {tmp}/site)."""
    import sys as _sys

    from squeeze_or_break.corpus import Collector

    script = ("import os,sys; p=sys.argv[1]; print('exists' if os.path.exists(p) else 'fresh'); "
              "os.makedirs(p, exist_ok=True)")
    recipe = {"id": "scratch", "license": "MIT", "samples": [
        {"id": f"s{i}", "kind": "command", "category": "x", "run": ["python", "-c", script, "{tmp}/site"],
         "facts": [{"type": "declared", "values": [{"kind": "line", "value": "fresh"}]}]} for i in range(2)]}
    out = {s.sample_id: s.output for s in Collector(recipe).collect()}
    assert out == {"s0": "fresh\n", "s1": "fresh\n"}, out


def test_fixed_clock_applies_only_to_date_dependent_commands(tmp_path, monkeypatch):
    """Only git (relative dates) and ls (date format) run under the fixed clock; not pytest, npm or other programs with time limits."""
    from squeeze_or_break.corpus import Collector
    from squeeze_or_break.corpus import collect as C

    c = Collector({"id": "x", "license": "MIT", "samples": []})
    assert c.needs_clock({"kind": "git-log"}) and c.needs_clock({"kind": "git-diff"})
    assert c.needs_clock({"kind": "command", "run": ["ls", "-laR", "src"]})
    assert not c.needs_clock({"kind": "pytest"})
    assert not c.needs_clock({"kind": "command", "run": ["npm", "ls", "--all"]})
    assert not c.needs_clock({"kind": "command", "run": ["python", "-m", "pip", "install", "x"]})
    # with libfaketime present, FAKETIME goes only into the environment of git and ls commands
    fake = tmp_path / "libfaketime.so.1"
    fake.write_bytes(b"")
    monkeypatch.setattr(C, "FAKETIME_LIB", str(fake))
    c._clocked({}, tmp_path)
    _, env_ls = c._command({"kind": "command", "id": "a", "run": ["ls", "-l"]}, tmp_path, {}, tmp_path)
    _, env_py = c._command({"kind": "pytest", "id": "b", "args": []}, tmp_path, {}, tmp_path)
    assert env_ls.get("FAKETIME") == "2026-11-30 00:00:00" and "LD_PRELOAD" in env_ls
    assert "FAKETIME" not in env_py and "LD_PRELOAD" not in env_py
