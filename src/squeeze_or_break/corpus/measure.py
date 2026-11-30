"""corpus 측정: 샘플 × 도구마다 압축하고 토큰 절감률과 정보 보존율을 잰다.

- 같은 샘플을 repeats번 압축해 출력 sha256이 모두 같은지(결정성) 본다. 지표는 첫 결과로 계산한다.
- 토큰 수는 counters(헤드라인 + 보조)로 센다. 카운터별 캐시를 쓴다.
- 엄격 보존: 압축 결과 텍스트에 남은 필수 정답 / 전체 필수 정답
- 복구 가능 보존: 압축 결과 + 도구가 포인터로 되찾은 원본(recovered)에 남은 필수 정답 / 전체

결과: results/corpus/<run_id>.jsonl (샘플×도구 한 줄) + <run_id>.meta.json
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
    # 비교 기준: snapshot(커밋된 샘플) 또는 fixture(같은 픽스처·같은 실행의 원본 명령 출력)
    baseline_source: str = "snapshot"
    baseline_sha256: str = ""
    baseline_matches_snapshot: bool = True
    tool_command: str | None = None  # 픽스처 도구가 실제로 실행한 명령 ("(passthrough) ..."면 도구가 손대지 않음)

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
    """결정성 비교용: 도구가 선언한 복구 포인터 안의 ID(16진 해시)를 <ID>로 가린다. 모든 도구에 같은 규칙.

    복구 ID는 보통 원본의 해시라, 원본에 실행마다 다른 값(임시 폴더 경로, 경과 시간)이 있으면 ID도 바뀐다.
    도구 출력의 내용이 같은데 ID만 다른 것을 비결정으로 세지 않는다. 토큰 수·보존율은 가리지 않은 원래 텍스트로 잰다.
    """
    for p in pointers:
        for pid in _POINTER_ID.findall(p):
            text = text.replace(pid, "<ID>")
    return text


def measure_one(sample: Sample, comp: Compressor, counters: CounterSet, run_id: str,
                repeats: int = 3) -> MeasureRow:
    outs = [comp.compress(sample) for _ in range(repeats)]
    first = outs[0]
    # 픽스처 방식이면 도구가 실행한 그 픽스처의 원본 출력·정답과 비교한다 (저장된 스냅샷이 아니라)
    base = first.baseline or sample
    shas = {(sha256_text(mask_recovery_ids(o.text, o.pointers)), sha256_text((o.baseline or sample).output))
            for o in outs}
    strict = preservation(base.facts, [first.text])
    recov = preservation(base.facts, [first.text, *first.recovered])
    return MeasureRow(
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
    )


def run_measure(samples: list[Sample], compressors: list[Compressor], counters: CounterSet,
                out_dir: Path, *, repeats: int = 3, argv: list[str] | None = None) -> tuple[str, Path]:
    from ..containers import image_versions, observed_interfaces

    if not samples:
        raise ValueError("no samples to measure")
    if os.environ.get("SOB_REQUIRE_NO_NETWORK") == "1":
        ifaces = observed_interfaces()
        if ifaces is None or set(ifaces) - {"lo"}:  # fail-closed: 네트워크가 실제로 꺼져 있어야 잰다
            raise ValueError(f"network is not disabled in this container (interfaces: {ifaces})")
    started = datetime.now(timezone.utc)
    stamp = started.strftime("%Y%m%dT%H%M%SZ")
    run_id = f"{stamp}-corpus-{uuid.uuid4().hex[:6]}"
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = [measure_one(s, c, counters, run_id, repeats) for c in compressors for s in samples]
    counters.save()
    path = out_dir / f"{run_id}.jsonl"
    path.write_text("".join(r.to_json() + "\n" for r in rows), encoding="utf-8", newline="\n")
    meta: dict[str, Any] = {
        "run_id": run_id,
        "sob_version": __version__,
        "started_at": started.isoformat(timespec="seconds"),  # 실제 측정 시각 (벽시계)
        "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        # 레시피 명령(픽스처 방식의 원본·도구 실행)이 보는 고정 시계. 샘플 meta의 clock과 같은 규칙이다.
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
    """도구마다 다른 이미지에서 잰 실행들을 한 표로 합친다. 같은 corpus·같은 카운터·같은 반복 수여야 한다.
    keep[path]가 있으면 그 실행에서 그 도구들만 쓴다."""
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
    """도구마다 가장 최근 실행 (가장 최근 실행과 같은 corpus digest만). {실행: 그 실행에서 쓸 도구}"""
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
