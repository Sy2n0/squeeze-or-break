"""corpus 측정기와 리포트."""

import json
import os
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
    """앞 5줄만 남기고, '전체 로그' 포인터를 남긴다 (복구 가능)."""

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
    assert a["deterministic"] is True
    assert meta["counters"]["headline"]["id"] == "words@test"
    assert meta["samples"] == len(SAMPLES) and len(meta["corpus_digest"]) == 64


def test_strict_vs_recoverable_and_reduction(tmp_path):
    rows, _ = run(tmp_path, [HeadCompressor()])
    a = summarize(rows)["head5"]
    assert a["words@test"]["total"] > 0.5
    assert a["strict"] < 1.0 and a["recoverable"] == 1.0  # 포인터로 되찾은 원본은 복구 가능에만 들어간다
    assert a["samples_losing_fact"] > 0 and a["samples_losing_fact_recoverable"] == 0
    assert all(r["pointers"] == ["/tmp/full.log"] for r in rows)


def test_nondeterministic_tool_is_flagged(tmp_path):
    rows, meta = run(tmp_path, [FlakyCompressor()])
    assert summarize(rows)["flaky"]["deterministic"] is False
    assert "**no**" in render(rows, meta)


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
    from squeeze_or_break.corpus.measure import latest_run

    rows, meta = load_run(latest_run(ROOT / "results/corpus"))
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    block = readme.split(README_START, 1)[1].split(README_END, 1)[0]
    assert render(rows, meta) in block
    assert meta["runtime"]["network"] == "none" and meta["runtime"]["interfaces"] == ["lo"]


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
            assert row["counts_before"][cs.headline.id] == host  # 컨테이너(Linux)와 호스트 값이 같다
    finally:
        shutil.rmtree(ROOT / out, ignore_errors=True)
