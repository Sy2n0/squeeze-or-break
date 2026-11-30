"""pytest elapsed-time pinning and the fixture method (compared with the raw output of the same run)."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from squeeze_or_break.corpus import Collector, load_corpus
from squeeze_or_break.corpus.collect import scrub_pytest_duration
from squeeze_or_break.corpus.compressors import FixtureCompressor
from squeeze_or_break.corpus.measure import load_run, run_measure
from squeeze_or_break.corpus.report import render, render_full, summarize
from squeeze_or_break.counters import BytesCounter, CounterSet

ROOT = Path(__file__).resolve().parents[1]
WRAPPER = Path(__file__).parent / "helpers" / "filter_wrapper.py"


# --- 1. elapsed time ----------------------------------------------------------------


@pytest.mark.parametrize("dur", ["0.29s", "4.25s", "57.36s", "65.33s (0:01:05)", "3600.00s (1:00:00)"])
def test_pytest_duration_becomes_TIME_with_same_width(dur):
    title = f"8 failed, 624 passed, 11322 subtests passed in {dur}"
    n = max((120 - len(title) - 2) // 2, 1)
    line = f"{'=' * n} {title} {'=' * n}"
    line += "=" if len(line) + 1 <= 120 else ""
    out = scrub_pytest_duration(f"head\n{line}\ntail")
    new = out.splitlines()[1]
    assert "<TIME>" in new and dur.split()[0] not in new
    assert len(new) == 120 and new.startswith("=") and new.endswith("=")
    # the result is the same whatever the time
    other = line.replace(dur, "0.01s")
    assert scrub_pytest_duration(other) == scrub_pytest_duration(line)


def test_quiet_mode_plain_summary_is_scrubbed():
    # pytest -q prints the summary without '=' decoration
    for line in ("19 failed, 6409 passed, 1 skipped, 55 subtests passed in 8.51s",
                 "3 failed, 23 passed in 65.33s (0:01:05)"):
        out = scrub_pytest_duration(f"x\n{line}\n")
        assert "<TIME>" in out and "8.51s" not in out and "65.33s" not in out


def test_duration_scrub_leaves_other_lines_alone():
    text = "tests/t.py::test_x PASSED in my words 4.25s\n===== FAILURES =====\n"
    assert scrub_pytest_duration(text) == text


def test_committed_pytest_samples_have_TIME_placeholder():
    for s in load_corpus(ROOT / "corpus/samples"):
        if s.meta["kind"] == "pytest":
            summary = [l for l in s.output.splitlines() if " in " in l and ("passed" in l or "failed" in l)][-1]
            assert "in <TIME>" in summary, s.sample_id


# --- 2. fixture method --------------------------------------------------------------


class KeepFailedTool(FixtureCompressor):
    """Fake fixture tool that keeps only FAILED lines (runs the command itself)."""

    name = "keep-failed"

    def version(self):
        return "test"

    def wrap(self, cmd, env):
        return [sys.executable, str(WRAPPER), "--keep", "FAILED", "--", *_on_path(cmd, env)]


def _on_path(cmd, env):
    # The tool receives the command as the agent typed it (python, git). This fake tool resolves the real file via PATH
    # (the Windows venv launcher can resolve short names of subprocesses outside the venv).
    return [shutil.which(cmd[0], path=env["PATH"]) or cmd[0], *cmd[1:]]


def _synthetic(tmp_path):
    repo = tmp_path / "origin"
    (repo / "pkg").mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "pkg" / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pkg" / "calc.py").write_text("def double(x):\n    return x + x\n", encoding="utf-8")
    (repo / "tests" / "test_calc.py").write_text(
        "from pkg.calc import double\n\n\ndef test_double():\n    assert double(3) == 6\n\n\n"
        "def test_zero():\n    assert double(0) == 0\n", encoding="utf-8")
    env = dict(os.environ, GIT_AUTHOR_NAME="A Person", GIT_AUTHOR_EMAIL="a@example.org",
               GIT_COMMITTER_NAME="A Person", GIT_COMMITTER_EMAIL="a@example.org",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    for args in (["init", "-q", "-b", "main"], ["add", "-A"], ["commit", "-q", "-m", "init"]):
        subprocess.run(["git", *args], cwd=repo, env=env, check=True, capture_output=True)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True).stdout.strip()
    recipe = {"id": "syn", "repo": str(repo), "commit": head, "license": "MIT", "samples": [
        {"id": "syn-pytest", "kind": "pytest", "category": "pytest-failure", "args": ["-v", "tests"],
         "mutation": {"file": "pkg/calc.py", "find": "return x + x", "replace": "return x + x + 1"}},
        {"id": "syn-log", "kind": "git-log", "category": "git-log", "args": ["-n", "3"]},
    ]}
    rdir = tmp_path / "recipes"
    rdir.mkdir()
    (rdir / "syn.yaml").write_text(yaml.safe_dump(recipe), encoding="utf-8")
    cache = tmp_path / "cache"
    Collector(recipe).fetch(cache)
    samples = Collector(recipe).collect(repo_cache=cache)
    return rdir, cache, samples


def test_collect_pair_runs_raw_and_wrapped_on_the_same_fixture(tmp_path):
    rdir, cache, samples = _synthetic(tmp_path)
    recipe = yaml.safe_load((rdir / "syn.yaml").read_text(encoding="utf-8"))
    raw, wrapped, code = Collector(recipe).collect_pair(
        "syn-pytest", lambda cmd, env: [sys.executable, str(WRAPPER), "--keep", "FAILED", "--", *_on_path(cmd, env)],
        cache)
    assert code != 0  # the tool passes on the command's exit code
    assert raw.output == samples[0].output  # the raw run matches snapshot collection
    assert wrapped.strip() and all("FAILED" in l for l in wrapped.strip().splitlines())
    # tool output gets the same substitutions as the raw output: no real temp path remains
    assert str(tmp_path) not in wrapped and str(tmp_path).replace("\\", "/") not in wrapped
    assert "tests/test_calc.py::test_double" in wrapped


def test_fixture_tool_is_compared_with_same_run_baseline(tmp_path):
    rdir, cache, samples = _synthetic(tmp_path)
    tool = KeepFailedTool(recipes_dir=rdir, repo_cache=cache)
    cs = CounterSet(BytesCounter(), [], tmp_path / "tok")
    _, path = run_measure(samples, [tool], cs, tmp_path / "out", repeats=2)
    rows, meta = load_run(path)
    by = {r["sample_id"]: r for r in rows}
    py, log = by["syn-pytest"], by["syn-log"]
    assert py["baseline_source"] == "fixture" and py["baseline_matches_snapshot"] is True
    assert py["counts_after"]["utf8-bytes"] < py["counts_before"]["utf8-bytes"]
    assert py["strict_found"] >= 2  # the FAILED line keeps the test_id and the start of the error
    assert py["strict_found"] < py["facts_required"]  # file:line was cut
    assert log["strict_found"] == 0  # git log has no FAILED lines
    assert all(r["deterministic"] for r in rows)
    a = summarize(rows)["keep-failed"]
    assert a["fixture"] == 2 and a["fixture_differs"] == 0
    text = render(rows, meta)
    assert "compared with the raw command output of the same fixture run" in text


def test_fixture_baseline_differing_from_snapshot_is_reported(tmp_path):
    rdir, cache, samples = _synthetic(tmp_path)
    stale = samples[1]
    stale.output = stale.output + "\nedited by hand\n"  # the snapshot differs from the actual run
    tool = KeepFailedTool(recipes_dir=rdir, repo_cache=cache)
    _, path = run_measure([stale], [tool], CounterSet(BytesCounter(), [], tmp_path / "tok"),
                          tmp_path / "out", repeats=1)
    rows, meta = load_run(path)
    assert rows[0]["baseline_matches_snapshot"] is False
    assert "keep-failed 1/1" in render(rows, meta)


def test_readme_table_includes_output_type_medians():
    from squeeze_or_break.corpus.measure import latest_run

    rows, meta = load_run(latest_run(ROOT / "results/corpus"))
    full = render_full(rows, meta)
    assert "### By output type" in full and "median / total" in full


# --- Docker: re-collection gives the same hash -------------------------------------------

needs_docker = pytest.mark.skipif(not (os.environ.get("SOB_DOCKER") or shutil.which("docker")),
                                  reason="docker not available")


@needs_docker
def test_pytest_sample_recollection_is_byte_identical():
    from squeeze_or_break.corpus import docker_runner as dr

    out = ROOT / ".sob" / "test-recollect"
    shutil.rmtree(out, ignore_errors=True)
    try:
        assert dr.collect_in_docker([ROOT / "corpus/recipes/tomli.yaml"], out,
                                    ["tomli-pytest-unicode-escape"], repo_root=ROOT) == 0
        [s] = load_corpus(out)
        official = load_corpus(ROOT / "corpus/samples")
        [o] = [x for x in official if x.sample_id == "tomli-pytest-unicode-escape"]
        assert s.output == o.output and s.meta["output_sha256"] == o.meta["output_sha256"]
    finally:
        shutil.rmtree(out, ignore_errors=True)


def test_rewritten_pytest_summary_duration_is_scrubbed():
    # summary lines rewritten by a tool are pinned with the same rule as the raw output (values that vary per run)
    for line in ("Pytest: 17 passed, 10 failed, 1 skipped in 0.24s",
                 "FAILED 3 failed, 2 passed in 65.33s (0:01:05)"):
        out = scrub_pytest_duration(line)
        assert "<TIME>" in out and "0.24s" not in out and "65.33s" not in out
    # time expressions in non-summary lines are left alone
    assert scrub_pytest_duration("assert retry finished in 2.5s") == "assert retry finished in 2.5s"


def test_elapsed_milliseconds_are_scrubbed_everywhere():
    from squeeze_or_break.corpus.collect import scrub_tool_durations

    assert scrub_tool_durations("# tool [npm] 5018→444 tokens (-92%) 429ms [adaptive]") == \
        "# tool [npm] 5018→444 tokens (-92%) <TIME> [adaptive]"
    assert scrub_tool_durations("params=500msg id=12ms3") == "params=500msg id=12ms3"  # parts of words stay
