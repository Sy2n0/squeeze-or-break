"""`sob verify-all`: recompute every published number from committed inputs and compare (fail-closed).

What is recomputed, with no caches involved:
1. Corpus: invariants (`corpus verify`), and every fact of every sample present in its raw output.
2. Headline runs (the latest run per tool for the current corpus): every run file in results/corpus must be one of them,
   all share the current corpus digest, and every run was measured with --network none.
3. Every result row, from results/corpus/<run_id>/outputs/<sample_id>/:
   - sha256 of the compressed, recovered and (if stored) baseline texts against the row,
   - token counts before/after with each counter's own count() (the token cache is not consulted),
   - strict and recoverable preservation (found counts and missing fact ids),
   - determinism from the stored per-repeat hashes (recovery IDs masked), and the stored differing repeats.
4. README leaderboard, README top block, docs/tradeoff.svg and docs/by-type.svg regenerated and compared byte for byte.
5. Hand-written prose in README.md and METHODOLOGY.md: no measured-looking number outside the generated blocks unless
   it is on the allow list in METHODOLOGY.md (`squeeze_or_break.numbers`).
6. Outreach drafts (local, gitignored): every template renders to its draft byte for byte, and no template has a
   measured-looking number outside a placeholder (`squeeze_or_break.outreach`). Without an outreach directory this
   step is skipped and the result line says so. Usage: verify_all [ROOT] [--outreach DIR] (default ROOT/outreach).

Exit codes: 0 everything matches, 1 mismatches found, 2 cannot verify (missing files, offline counter unavailable).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from .corpus.collect import load_corpus, sha256_text
from .corpus.facts import Fact, preservation

RESULTS = Path("results/corpus")
SAMPLES = Path("corpus/samples")


class CannotVerify(RuntimeError):
    pass


def _read(p: Path) -> str:
    if not p.is_file():
        raise CannotVerify(f"missing {p.as_posix()}")
    return p.read_bytes().decode("utf-8")


def verify_corpus(root: Path) -> list[str]:
    from .corpus.verify import verify_corpus as invariants

    problems = [f"corpus {sid}: {p}" for sid, ps in invariants(root / SAMPLES).items() for p in ps]
    for s in load_corpus(root / SAMPLES):
        pres = preservation(s.facts, [s.output])
        if pres.found != pres.total:
            problems.append(f"corpus {s.sample_id}: facts missing from raw output: {pres.missing}")
    return problems


def _offline_counters():
    from .counters import load_counters

    cs = load_counters()
    for c in cs.all:
        if c.describe().get("kind") == "estimate":
            raise CannotVerify(f"counter {c.id} needs the network; verify-all only recomputes offline counters")
    return cs


def verify_row(root: Path, run_id: str, row: dict, samples: dict, counters) -> list[str]:
    from .corpus.measure import mask_recovery_ids, outputs_dir

    where = f"{row['tool']} {row['sample_id']} ({run_id})"
    sample = samples.get(row["sample_id"])
    if sample is None:
        return [f"{where}: sample not in corpus"]
    d = outputs_dir(root / RESULTS, run_id) / row["sample_id"]
    problems: list[str] = []

    if row.get("baseline_matches_snapshot", True):
        base_text, base_facts = sample.output, sample.facts
    else:
        base_text = _read(d / "baseline.txt")
        base_facts = [Fact(**f) for f in json.loads(_read(d / "baseline-facts.json"))]
    if sha256_text(base_text) != row["baseline_sha256"]:
        problems.append(f"{where}: baseline sha256 differs")

    text = _read(d / "compressed.txt")
    if sha256_text(text) != row["output_sha256"]:
        problems.append(f"{where}: compressed.txt sha256 differs from the row")
    recovered = [_read(d / f"recovered-{n}.txt") for n in range(1, len(row.get("recovered_sha256", [])) + 1)]
    if [sha256_text(r) for r in recovered] != row.get("recovered_sha256", []):
        problems.append(f"{where}: recovered texts differ from the row")
    extra = sorted(p.name for p in d.glob("recovered-*.txt"))[len(recovered):]
    if extra:
        problems.append(f"{where}: unexpected files {extra}")

    for c in counters.all:  # no cache: count again
        for key, t in (("counts_before", base_text), ("counts_after", text)):
            want = row[key].get(c.id)
            if want is None:
                problems.append(f"{where}: {key} has no value for counter {c.id}")
            elif c.count(t) != want:
                problems.append(f"{where}: {key}[{c.id}] recomputes to {c.count(t)}, row has {want}")

    strict = preservation(base_facts, [text])
    recov = preservation(base_facts, [text, *recovered])
    for name, got, want in (("facts_required", strict.total, row["facts_required"]),
                            ("strict_found", strict.found, row["strict_found"]),
                            ("recoverable_found", recov.found, row["recoverable_found"]),
                            ("strict_missing", strict.missing, row["strict_missing"]),
                            ("recoverable_missing", recov.missing, row["recoverable_missing"])):
        if got != want:
            problems.append(f"{where}: {name} recomputes to {got!r}, row has {want!r}")

    masked = row.get("repeat_sha256_masked", [])
    bases = row.get("repeat_baseline_sha256", [])
    if len(masked) != row["repeats"] or len(bases) != row["repeats"]:
        problems.append(f"{where}: per-repeat hashes missing ({len(masked)}/{len(bases)} of {row['repeats']})")
    else:
        if sha256_text(mask_recovery_ids(text, row["pointers"])) != masked[0]:
            problems.append(f"{where}: masked sha256 of repeat 1 differs")
        for k in range(1, row["repeats"]):
            f = d / f"repeat-{k + 1}.txt"
            if masked[k] != masked[0]:
                if not f.is_file():
                    problems.append(f"{where}: differing repeat {k + 1} has no stored text")
            elif f.exists():
                problems.append(f"{where}: repeat-{k + 1}.txt stored although identical to repeat 1")
        det = len(set(zip(masked, bases))) == 1
        if det != row["deterministic"]:
            problems.append(f"{where}: deterministic recomputes to {det}, row has {row['deterministic']}")
    return problems


def verify_runs(root: Path) -> tuple[list[str], list[dict], dict]:
    from .corpus.measure import corpus_digest, latest_runs_per_tool, load_run, merge_runs

    results = root / RESULTS
    keep = latest_runs_per_tool(results)
    problems = []
    used = {p.resolve() for p in keep}
    for p in sorted(results.glob("*.jsonl")):
        if p.resolve() not in used:
            problems.append(f"run {p.name} is not used by the report; delete it (superseded runs are listed in METHODOLOGY.md)")
    samples = {s.sample_id: s for s in load_corpus(root / SAMPLES)}
    digest = corpus_digest(list(samples.values()))
    counters = _offline_counters()
    for path, tools in keep.items():
        rows, meta = load_run(path)
        if meta["corpus_digest"] != digest:
            problems.append(f"run {meta['run_id']}: corpus digest differs from the committed corpus")
        rt = meta.get("runtime", {})
        if rt.get("network") != "none" or rt.get("interfaces") != ["lo"]:
            problems.append(f"run {meta['run_id']}: not measured with --network none")
        tool_ids = {c.id for c in counters.all}
        if {meta["counters"]["headline"]["id"], *(c["id"] for c in meta["counters"]["secondary"])} != tool_ids:
            problems.append(f"run {meta['run_id']}: counters differ from configs/tokens.yaml")
        for row in rows:
            if row["tool"] in tools:
                problems += verify_row(root, meta["run_id"], row, samples, counters)
        seen = {r["sample_id"] for r in rows}
        if seen != set(samples):
            problems.append(f"run {meta['run_id']}: rows cover {len(seen)} samples, corpus has {len(samples)}")
    rows, meta = merge_runs(list(keep), keep)
    return problems, rows, meta


def verify_published(root: Path, rows: list[dict], meta: dict) -> list[str]:
    from .corpus.chart import render_svg, render_types_svg
    from .corpus.report import (CHART_END, CHART_PATH, CHART_START, README_END, README_START, TYPES_CHART_PATH,
                                render_full, render_tradeoff)

    problems = []
    readme = _read(root / "README.md")
    for start, end, body, name in ((README_START, README_END, render_full(rows, meta), "leaderboard"),
                                   (CHART_START, CHART_END, render_tradeoff(rows, meta), "top block")):
        if start not in readme or end not in readme:
            raise CannotVerify(f"README has no {name} markers")
        block = readme.split(start, 1)[1].split(end, 1)[0]
        if body not in block:
            problems.append(f"README {name} differs from the regenerated text (run `sob corpus report --readme`)")
    for path, svg in ((CHART_PATH, render_svg(rows, meta)), (TYPES_CHART_PATH, render_types_svg(rows, meta))):
        if not (root / path).is_file():
            raise CannotVerify(f"{path} is missing (run `sob corpus report --readme`)")
        if _read(root / path) != svg:
            problems.append(f"{path} differs from the regenerated chart (run `sob corpus report --readme`)")
    return problems


def verify_prose(root: Path) -> list[str]:
    from .numbers import check_prose

    try:
        return check_prose(root)
    except ValueError as e:
        raise CannotVerify(str(e)) from e


def _args(argv: list[str]) -> tuple[Path, Path | None]:
    root, outreach, rest = None, None, list(argv)
    while rest:
        a = rest.pop(0)
        if a == "--outreach":
            if not rest:
                raise CannotVerify("--outreach needs a directory")
            outreach = Path(rest.pop(0)).resolve()
        elif root is None:
            root = Path(a)
        else:
            raise CannotVerify(f"unexpected argument {a}")
    return root or Path("."), outreach


def main(argv: list[str] | None = None) -> int:
    import os

    from . import outreach as outreach_mod

    try:
        root, outreach_dir = _args(argv or [])
    except CannotVerify as e:
        print(f"sob verify-all: ERROR {e}", file=sys.stderr)
        return 2
    outreach_dir = outreach_dir or (root / "outreach").resolve()
    cwd = Path.cwd()
    os.chdir(root)
    try:
        problems = verify_corpus(Path("."))
        run_problems, rows, meta = verify_runs(Path("."))
        problems += run_problems
        problems += verify_published(Path("."), rows, meta)
        problems += verify_prose(Path("."))
        out_problems, out_status = outreach_mod.verify(outreach_dir, rows, meta, RESULTS)
        problems += out_problems
    except CannotVerify as e:
        print(f"sob verify-all: ERROR cannot verify: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # an unexpected failure is not a pass
        print(f"sob verify-all: ERROR {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    finally:
        os.chdir(cwd)
    for p in problems:
        print(f"sob verify-all: {p}", file=sys.stderr)
    if problems:
        print(f"sob verify-all: {len(problems)} mismatch(es)", file=sys.stderr)
        return 1
    print(f"sob verify-all: OK ({len(rows)} rows, {meta['samples']} samples, runs {meta['run_id']}; {out_status})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
