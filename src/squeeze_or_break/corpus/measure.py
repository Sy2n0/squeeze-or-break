"""Corpus measurement: compress every sample with every tool; measure token reduction and information preservation.

- Each sample is compressed `repeats` times; all output sha256s must match (determinism). Metrics use the first result.
- Tokens are counted with the counters (headline + secondary), each with its own cache.
- Strict preservation: required facts still in the compressed text / all required facts
- Recoverable preservation: required facts in the compressed text + originals the tool recovered via pointers / all

Output: results/corpus/<run_id>.jsonl (one line per sample x tool) + <run_id>.meta.json
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import sys
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .. import __version__
from ..counters import CounterSet
from .collect import Sample, sha256_text
from .compressors import Compressor
from .facts import preservation


@dataclass
class MeasureRow:
    run_id: str
    sample_id: str
    category: str
    tool: str
    tool_version: str
    method: str
    repeats: int
    deterministic: bool
    output_sha256: str
    counts_before: dict[str, int]
    counts_after: dict[str, int]
    facts_required: int
    strict_found: int
    recoverable_found: int
    strict_missing: list[str] = field(default_factory=list)
    recoverable_missing: list[str] = field(default_factory=list)
    pointers: list[str] = field(default_factory=list)
    error: str | None = None
    # baseline: snapshot (committed sample) or fixture (raw command output from the same fixture and run)
    baseline_source: str = "snapshot"
    baseline_sha256: str = ""
    baseline_matches_snapshot: bool = True
    tool_command: str | None = None  # the command a fixture tool actually ran ("(passthrough) ..." means the tool left it unchanged)
    # sha256 of each repeat's output with recovery IDs masked (the determinism check recomputes from these)
    repeat_sha256_masked: list[str] = field(default_factory=list)
    recovered_sha256: list[str] = field(default_factory=list)  # sha256 of each recovered text, in order
    repeat_baseline_sha256: list[str] = field(default_factory=list)  # sha256 of each repeat's baseline (raw) output

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, sort_keys=True)


def corpus_digest(samples: list[Sample]) -> str:
    h = hashlib.sha256()
    for s in sorted(samples, key=lambda x: x.sample_id):
        h.update(s.sample_id.encode() + b"\0" + s.meta["output_sha256"].encode() + b"\0")
        h.update(json.dumps([f.to_dict() for f in s.facts], sort_keys=True).encode() + b"\0")
    return h.hexdigest()


_POINTER_ID = re.compile(r"[0-9a-f]{6,64}")


def mask_recovery_ids(text: str, pointers: list[str]) -> str:
    """For the determinism check: mask the IDs (hex hashes) inside recovery pointers the tool declared as <ID>. Same rule for every tool.

    A recovery ID is usually a hash of the raw output, so it changes when the raw output contains per-run values (temp paths, elapsed time).
    Identical tool output with only a different ID is not counted as nondeterminism. Tokens and preservation use the unmasked text.
    """
    for p in pointers:
        for pid in _POINTER_ID.findall(p):
            text = text.replace(pid, "<ID>")
    return text


def measure_one(sample: Sample, comp: Compressor, counters: CounterSet, run_id: str,
                repeats: int = 3) -> tuple[MeasureRow, dict]:
    """Measure one sample with one tool. Returns the row and the texts needed to recompute it (see save_outputs)."""
    outs = [comp.compress(sample) for _ in range(repeats)]
    first = outs[0]
    # With the fixture method, compare with the raw output and facts of the fixture the tool ran in (not the stored snapshot)
    base = first.baseline or sample
    masked = [mask_recovery_ids(o.text, o.pointers) for o in outs]
    shas = {(sha256_text(m), sha256_text((o.baseline or sample).output)) for m, o in zip(masked, outs)}
    strict = preservation(base.facts, [first.text])
    recov = preservation(base.facts, [first.text, *first.recovered])
    row = MeasureRow(
        run_id=run_id,
        sample_id=sample.sample_id,
        category=sample.meta.get("category", sample.meta.get("kind", "?")),
        tool=comp.name,
        tool_version=comp.version(),
        method=comp.method,
        repeats=repeats,
        deterministic=len(shas) == 1,
        output_sha256=sha256_text(first.text),
        counts_before=counters.counts(base.output),
        counts_after=counters.counts(first.text),
        facts_required=strict.total,
        strict_found=strict.found,
        recoverable_found=recov.found,
        strict_missing=strict.missing,
        recoverable_missing=recov.missing,
        pointers=first.pointers,
        error=next((o.error for o in outs if o.error), None),
        baseline_source="fixture" if first.baseline is not None else "snapshot",
        baseline_sha256=sha256_text(base.output),
        baseline_matches_snapshot=base.output == sample.output,
        tool_command=first.command,
        repeat_sha256_masked=[sha256_text(m) for m in masked],
        recovered_sha256=[sha256_text(r) for r in first.recovered],
        repeat_baseline_sha256=[sha256_text((o.baseline or sample).output) for o in outs],
    )
    artifacts = {
        "compressed": first.text,
        "recovered": list(first.recovered),
        # other repeats are kept only when they differ from the first (after masking recovery IDs)
        "repeats": {k + 1: o.text for k, (m, o) in enumerate(zip(masked, outs)) if k and m != masked[0]},
        # a fixture baseline is kept only when it differs from the committed snapshot
        "baseline": None if base.output == sample.output else (base.output, [f.to_dict() for f in base.facts]),
    }
    return row, artifacts


def outputs_dir(out_dir: Path, run_id: str) -> Path:
    return Path(out_dir) / run_id / "outputs"


def save_outputs(out_dir: Path, run_id: str, sample_id: str, artifacts: dict) -> None:
    """results/corpus/<run_id>/outputs/<sample_id>/: compressed.txt, recovered-<n>.txt, repeat-<k>.txt (only if
    different), baseline.txt + baseline-facts.json (only if the fixture baseline differs from the snapshot).
    Written as exact bytes (UTF-8, no newline translation), so token counts and preservation can be recomputed."""
    d = outputs_dir(out_dir, run_id) / sample_id
    d.mkdir(parents=True, exist_ok=True)
    (d / "compressed.txt").write_bytes(artifacts["compressed"].encode("utf-8"))
    for n, text in enumerate(artifacts["recovered"], 1):
        (d / f"recovered-{n}.txt").write_bytes(text.encode("utf-8"))
    for k, text in artifacts["repeats"].items():
        (d / f"repeat-{k}.txt").write_bytes(text.encode("utf-8"))
    if artifacts["baseline"] is not None:
        text, facts = artifacts["baseline"]
        (d / "baseline.txt").write_bytes(text.encode("utf-8"))
        (d / "baseline-facts.json").write_text(json.dumps(facts, ensure_ascii=False, indent=2) + "\n",
                                               encoding="utf-8", newline="\n")


def run_measure(samples: list[Sample], compressors: list[Compressor], counters: CounterSet,
                out_dir: Path, *, repeats: int = 3, argv: list[str] | None = None) -> tuple[str, Path]:
    from ..containers import image_versions, observed_interfaces

    if not samples:
        raise ValueError("no samples to measure")
    if os.environ.get("SOB_REQUIRE_NO_NETWORK") == "1":
        ifaces = observed_interfaces()
        if ifaces is None or set(ifaces) - {"lo"}:  # fail-closed: measure only if the network is really off
            raise ValueError(f"network is not disabled in this container (interfaces: {ifaces})")
    started = datetime.now(timezone.utc)
    stamp = started.strftime("%Y%m%dT%H%M%SZ")
    run_id = f"{stamp}-corpus-{uuid.uuid4().hex[:6]}"
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    for c in compressors:
        for s in samples:
            row, artifacts = measure_one(s, c, counters, run_id, repeats)
            save_outputs(out_dir, run_id, s.sample_id, artifacts)
            rows.append(row)
    counters.save()
    path = out_dir / f"{run_id}.jsonl"
    path.write_text("".join(r.to_json() + "\n" for r in rows), encoding="utf-8", newline="\n")
    meta: dict[str, Any] = {
        "run_id": run_id,
        "sob_version": __version__,
        "started_at": started.isoformat(timespec="seconds"),  # real measurement time (wall clock)
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        # Fixed clock seen by recipe commands (raw and tool runs of the fixture method). Same rule as the sample meta clock.
        "clock": {"rule": "git and ls commands (raw and tool runs) run under a frozen libfaketime clock at the "
                          "pinned commit time + 1 day; other commands use the real clock",
                  "libfaketime": (image_versions() or {}).get("libfaketime")},
        "corpus_digest": corpus_digest(samples),
        "samples": len(samples),
        "repeats": repeats,
        "counters": counters.describe(),
        "tools": [c.describe() for c in compressors],
        "argv": argv or [],
        "runtime": {
            "where": os.environ.get("SOB_COLLECTOR_RUNTIME", "host"),
            "platform": platform.system(),
            "python": sys.version.split()[0],
            "image": json.loads(os.environ["SOB_IMAGE_JSON"]) if os.environ.get("SOB_IMAGE_JSON") else None,
            "image_tools": image_versions(),
            "network": os.environ.get("SOB_NETWORK", "host"),
            "interfaces": observed_interfaces() if os.environ.get("SOB_NETWORK") else None,
        },
    }
    (out_dir / f"{run_id}.meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
                                                encoding="utf-8", newline="\n")
    return run_id, path


def load_run(path: Path) -> tuple[list[dict], dict]:
    rows = [json.loads(l) for l in Path(path).read_text(encoding="utf-8").splitlines() if l.strip()]
    meta = json.loads(Path(str(path)[: -len(".jsonl")] + ".meta.json").read_text(encoding="utf-8"))
    return rows, meta


def merge_runs(paths: list[Path], keep: dict[Path, set[str]] | None = None) -> tuple[list[dict], dict]:
    """Combine runs measured in different images per tool into one table. They must share corpus, counters and repeats.
    If keep[path] is given, only those tools are taken from that run."""
    loaded = []
    for p in paths:
        rows, m = load_run(p)
        if keep is not None and p in keep:
            rows = [r for r in rows if r["tool"] in keep[p]]
            m = dict(m, tools=[d for d in m["tools"] if d["name"] in keep[p]])
        loaded.append((rows, m))
    if not loaded:
        raise ValueError("no runs to merge")
    base = loaded[0][1]
    for _, m in loaded[1:]:
        for key in ("corpus_digest", "repeats"):
            if m[key] != base[key]:
                raise ValueError(f"cannot merge runs with different {key}: {base['run_id']} vs {m['run_id']}")
        if m["counters"]["headline"]["id"] != base["counters"]["headline"]["id"]:
            raise ValueError(f"cannot merge runs counted with different counters: {base['run_id']} vs {m['run_id']}")
    seen: set[str] = set()
    for rows, m in loaded:
        tools = {r["tool"] for r in rows}
        if tools & seen:
            raise ValueError(f"tool measured in more than one run: {sorted(tools & seen)}")
        seen |= tools
    meta = dict(base)
    meta["run_id"] = ", ".join(m["run_id"] for _, m in loaded)
    meta["tools"] = [d for _, m in loaded for d in m["tools"]]
    meta["runs"] = [{"run_id": m["run_id"], "tools": [d["name"] for d in m["tools"]], "runtime": m["runtime"]}
                    for _, m in loaded]
    return [r for rows, _ in loaded for r in rows], meta


def latest_runs_per_tool(out_dir: Path) -> dict[Path, set[str]]:
    """Latest run per tool (only runs with the same corpus digest as the latest run). {run: tools to take from it}"""
    runs = sorted(Path(out_dir).glob("*-corpus-*.jsonl"))
    if not runs:
        raise FileNotFoundError(f"no corpus runs in {out_dir}")
    digest = load_run(runs[-1])[1]["corpus_digest"]
    pick: dict[str, Path] = {}
    for p in runs:
        _, m = load_run(p)
        if m["corpus_digest"] != digest:
            continue
        for d in m["tools"]:
            pick[d["name"]] = p
    out: dict[Path, set[str]] = {}
    for tool, p in pick.items():
        out.setdefault(p, set()).add(tool)
    return dict(sorted(out.items()))


def latest_run(out_dir: Path) -> Path:
    runs = sorted(Path(out_dir).glob("*-corpus-*.jsonl"))
    if not runs:
        raise FileNotFoundError(f"no corpus runs in {out_dir}")
    return runs[-1]
