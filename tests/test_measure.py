"""Corpus measurement and report."""

import json
import os
import re
import shutil
from pathlib import Path

import pytest

from squeeze_or_break.corpus import load_corpus
from squeeze_or_break.corpus.compressors import Compressed, Compressor, IdentityCompressor
from squeeze_or_break.corpus.measure import load_run, run_measure
from squeeze_or_break.corpus.report import README_END, README_START, render, summarize, update_readme
from squeeze_or_break.counters import BytesCounter, Counter, CounterSet

ROOT = Path(__file__).resolve().parents[1]
SAMPLES = load_corpus(ROOT / "corpus/samples")


class WordCounter(Counter):
    name, kind = "words", "approx"

    @property
    def id(self):
        return "words@test"

    @property
    def label(self):
        return "words (not Claude's tokenizer, approximate)"

    def count(self, text):
        return len(text.split())


class HeadCompressor(Compressor):
    """Keeps the first 5 lines and leaves a 'full log' pointer (recoverable)."""

    name, method = "head5", "snapshot"

    def version(self):
        return "test"

    def compress(self, sample):
        head = "\n".join(sample.output.splitlines()[:5])
        return Compressed(head + "\n[full log: /tmp/full.log]", recovered=[sample.output],
                          pointers=["/tmp/full.log"])


class FlakyCompressor(Compressor):
    name, method = "flaky", "snapshot"

    def __init__(self):
        self.n = 0

    def version(self):
        return "test"

    def compress(self, sample):
        self.n += 1
        return Compressed(sample.output[: 100 + self.n])


def counters(tmp_path):
    return CounterSet(WordCounter(), [BytesCounter()], tmp_path / "cache")


def run(tmp_path, comps):
    run_id, path = run_measure(SAMPLES, comps, counters(tmp_path), tmp_path / "out", repeats=3)
    return load_run(path)


def test_identity_is_zero_reduction_full_preservation(tmp_path):
    rows, meta = run(tmp_path, [IdentityCompressor()])
    assert len(rows) == len(SAMPLES)
    a = summarize(rows)["identity"]
    assert a["words@test"]["total"] == 0.0 and a["utf8-bytes"]["total"] == 0.0
    assert a["strict"] == 1.0 and a["recoverable"] == 1.0 and a["samples_losing_fact"] == 0
    assert a["deterministic"] is True and a["repeats_differ"] == 0
    assert f"| 0 / {len(SAMPLES)} |" in render(rows, meta)
    assert "not a fixed property of the tool" in render(rows, meta)
    assert meta["counters"]["headline"]["id"] == "words@test"
    assert meta["samples"] == len(SAMPLES) and len(meta["corpus_digest"]) == 64


def test_strict_vs_recoverable_and_reduction(tmp_path):
    rows, _ = run(tmp_path, [HeadCompressor()])
    a = summarize(rows)["head5"]
    assert a["words@test"]["total"] > 0.5
    assert a["strict"] < 1.0 and a["recoverable"] == 1.0  # originals recovered through the pointer count only as recoverable
    assert a["samples_losing_fact"] > 0 and a["samples_losing_fact_recoverable"] == 0
    assert all(r["pointers"] == ["/tmp/full.log"] for r in rows)


def test_nondeterministic_tool_is_flagged(tmp_path):
    rows, meta = run(tmp_path, [FlakyCompressor()])
    assert summarize(rows)["flaky"]["deterministic"] is False
    assert re.search(r"\| \*\*[1-9]\d* / \d+\*\* \|", render(rows, meta))  # samples whose repeats differed


class MlLikeCompressor(Compressor):
    """A tool that, like an ML compressor, sometimes picks one different word: same length and token count, different content."""

    name, method = "ml-like", "snapshot"

    def __init__(self, flip_on: int):
        self.n, self.flip_on = 0, flip_on

    def version(self):
        return "test"

    def compress(self, sample):
        self.n += 1
        words = sample.output.split()[:20]
        if self.n % 3 == self.flip_on % 3 and len(words) > 3:  # keeps a different word in only one of 3 runs
            words[2], words[3] = words[3], words[2]
        return Compressed(" ".join(words))


@pytest.mark.parametrize("flip_on", [1, 2, 3])  # even if only the first, middle or last repeat differs
def test_ml_output_varying_in_one_repeat_is_flagged(tmp_path, flip_on):
    rows, meta = run(tmp_path, [MlLikeCompressor(flip_on)])
    assert summarize(rows)["ml-like"]["deterministic"] is False
    assert all(r["deterministic"] is False for r in rows if len(r["output_sha256"]) == 64)
    assert re.search(r"\| \*\*[1-9]\d* / \d+\*\* \|", render(rows, meta))  # samples whose repeats differed


def test_report_labels_approximation_and_estimate(tmp_path):
    rows, meta = run(tmp_path, [IdentityCompressor(), HeadCompressor()])
    text = render(rows, meta)
    assert "not Claude's tokenizer" in text and "approximation" in text
    assert "estimate based on tokens" in text and "subscription limits" in text
    assert text.index("identity (no compression)") < text.index("head5")
    meta2 = json.loads(json.dumps(meta))
    meta2["counters"]["headline"].update(kind="estimate", label="Anthropic token counting API (estimate)")
    assert "documented as an estimate" in render(rows, meta2)
    assert "not Claude's tokenizer**" not in render(rows, meta2)


def test_readme_update_only_between_markers():
    base = f"intro\n{README_START}\nold\n{README_END}\noutro\n"
    out = update_readme(base, "| new |")
    assert out.startswith("intro\n") and out.endswith("\noutro\n") and "| new |" in out and "old" not in out
    with pytest.raises(ValueError):
        update_readme("no markers", "x")


def test_readme_leaderboard_is_generated_from_committed_run():
    from squeeze_or_break.corpus.measure import latest_runs_per_tool, merge_runs

    keep = latest_runs_per_tool(ROOT / "results/corpus")
    rows, meta = merge_runs(list(keep), keep)
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    block = readme.split(README_START, 1)[1].split(README_END, 1)[0]
    assert render(rows, meta) in block
    for run in meta["runs"]:  # every measurement container ran without a network
        assert run["runtime"]["network"] == "none" and run["runtime"]["interfaces"] == ["lo"], run["run_id"]


needs_docker = pytest.mark.skipif(not (os.environ.get("SOB_DOCKER") or shutil.which("docker")),
                                  reason="docker not available")


@needs_docker
@pytest.mark.skipif(not (ROOT / ".sob/cache/tiktoken/o200k_base.tiktoken").is_file(),
                    reason="run `sob tokens fetch`")
def test_measure_in_docker_matches_host_counts():
    import subprocess
    import sys

    out = ".sob/test-measure"
    shutil.rmtree(ROOT / out, ignore_errors=True)
    try:
        r = subprocess.run([sys.executable, "-m", "squeeze_or_break.cli", "corpus", "measure", "--docker",
                            "--repeats", "1", "--out", out], cwd=ROOT, capture_output=True, text=True)
        assert r.returncode == 0, r.stderr[-2000:]
        rows, meta = load_run(next((ROOT / out).glob("*.jsonl")))
        assert meta["runtime"]["network"] == "none" and meta["runtime"]["interfaces"] == ["lo"]
        from squeeze_or_break.counters import load_counters

        cs = load_counters(root=ROOT)
        by_id = {s.sample_id: s for s in SAMPLES}
        for row in rows:
            host = cs.headline.count(by_id[row["sample_id"]].output)
            assert row["counts_before"][cs.headline.id] == host  # container (Linux) and host give the same value
    finally:
        shutil.rmtree(ROOT / out, ignore_errors=True)


def _run_file(d, run_id, tool, digest="d", head="tiktoken", repeats=3):
    row = {"run_id": run_id, "sample_id": "s1", "category": "c", "tool": tool, "tool_version": "1",
           "method": "fixture", "repeats": repeats, "deterministic": True, "output_sha256": "x", "baseline_sha256": "y",
           "counts_before": {head: 100}, "counts_after": {head: 120 if tool == "grower" else 40},
           "facts_required": 2, "strict_found": 2, "recoverable_found": 2}
    meta = {"run_id": run_id, "corpus_digest": digest, "repeats": repeats, "samples": 1,
            "counters": {"headline": {"id": head, "name": head, "label": head, "kind": "approx"}, "secondary": []},
            "tools": [{"name": tool, "method": "fixture", "version": "1"}], "runtime": {"network": "none"}}
    (d / f"{run_id}.jsonl").write_text(json.dumps(row) + "\n", encoding="utf-8")
    (d / f"{run_id}.meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return d / f"{run_id}.jsonl"


def test_report_merges_latest_run_per_tool_and_counts_grown(tmp_path):
    from squeeze_or_break.corpus.measure import latest_runs_per_tool, merge_runs

    _run_file(tmp_path, "20260101T000000Z-corpus-aaaaaa", "shrinker")
    _run_file(tmp_path, "20260102T000000Z-corpus-bbbbbb", "grower")
    newest = _run_file(tmp_path, "20260103T000000Z-corpus-cccccc", "shrinker")
    keep = latest_runs_per_tool(tmp_path)
    assert set(keep) == {tmp_path / "20260102T000000Z-corpus-bbbbbb.jsonl", newest}
    rows, meta = merge_runs(list(keep), keep)
    assert {r["tool"] for r in rows} == {"shrinker", "grower"} and len(rows) == 2
    text = render(rows, meta)
    grower = next(l for l in text.splitlines() if l.startswith("| grower"))
    assert "**-20%**" in grower and "| 1 / 1 |" in grower  # one sample with more tokens (headline: whole percent)
    assert text.index("| shrinker") < text.index("| grower")  # ordered by median


def test_report_refuses_to_merge_different_corpus_or_counter(tmp_path):
    from squeeze_or_break.corpus.measure import merge_runs

    a = _run_file(tmp_path, "20260101T000000Z-corpus-aaaaaa", "x")
    b = _run_file(tmp_path, "20260102T000000Z-corpus-bbbbbb", "y", digest="other")
    c = _run_file(tmp_path, "20260103T000000Z-corpus-cccccc", "z", head="bytes")
    with pytest.raises(ValueError, match="corpus_digest"):
        merge_runs([a, b])
    with pytest.raises(ValueError, match="counters"):
        merge_runs([a, c])


class PointerIdCompressor(Compressor):
    """Same content, only the recovery ID changes per run (when the raw output's temp path goes into the hash)."""

    name, method = "pointer-id", "snapshot"

    def __init__(self):
        self.n = 0

    def version(self):
        return "test"

    def compress(self, sample):
        self.n += 1
        pid = f"{self.n:016x}"
        return Compressed(sample.output[:50] + f"\n[full output: tool recall {pid}]",
                          pointers=[f"tool recall {pid}"], recovered=[sample.output])


def test_changing_recovery_id_alone_is_not_nondeterminism(tmp_path):
    rows, _ = run(tmp_path, [PointerIdCompressor()])
    assert all(r["deterministic"] for r in rows)
    # only IDs of declared pointers are masked: a change in content is still caught as nondeterminism
    from squeeze_or_break.corpus.measure import mask_recovery_ids

    assert mask_recovery_ids("a [x 00ab12cd]", ["x 00ab12cd"]) == mask_recovery_ids("a [x 99ff0011]", ["x 99ff0011"])
    assert mask_recovery_ids("a [x 00ab12cd]", ["x 00ab12cd"]) != mask_recovery_ids("b [x 99ff0011]", ["x 99ff0011"])


def test_readme_chart_and_svg_are_generated_from_committed_runs():
    from squeeze_or_break.corpus.chart import render_svg
    from squeeze_or_break.corpus.measure import latest_runs_per_tool, merge_runs
    from squeeze_or_break.corpus.report import CHART_END, CHART_PATH, CHART_START, render_tradeoff

    keep = latest_runs_per_tool(ROOT / "results/corpus")
    rows, meta = merge_runs(list(keep), keep)
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert readme.index(CHART_START) < readme.index("## Why")  # at the top
    block = readme.split(CHART_START, 1)[1].split(CHART_END, 1)[0]
    assert render_tradeoff(rows, meta) in block
    assert (ROOT / CHART_PATH).read_bytes().decode("utf-8").replace("\r\n", "\n") == render_svg(rows, meta)

    from squeeze_or_break.corpus.chart import render_types_svg
    from squeeze_or_break.corpus.report import TYPES_CHART_PATH

    assert (ROOT / TYPES_CHART_PATH).read_bytes().decode("utf-8").replace("\r\n", "\n") == render_types_svg(rows, meta)
    by_type = readme.index("### By output type")
    assert by_type < readme.index(f"]({TYPES_CHART_PATH})") < readme.index("| Tool | Output type |")


def test_coverage_counts_only_samples_the_tool_changed(tmp_path):
    from squeeze_or_break.corpus.report import summarize

    rows, meta = run(tmp_path, [HeadCompressor(), IdentityCompressor()])
    a = summarize(rows)
    assert a["identity"]["changed"] == 0 and a["identity"]["words@test"]["median_changed"] is None
    assert a["head5"]["changed"] == len(SAMPLES)
    text = render(rows, meta)
    assert "Coverage (output changed)" in text and "Median on changed samples" in text
    assert "depend on the corpus mix" in text
