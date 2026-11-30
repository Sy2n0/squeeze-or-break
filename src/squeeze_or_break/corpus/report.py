"""corpus 측정 결과로 마크다운 순위표를 만든다. README 수치는 항상 이것으로 생성한다.

집계 규칙
- 헤드라인 토큰 절감률 = 샘플별 절감률(1 - 압축 후 / 압축 전)의 **중앙값**. 큰 샘플 몇 개가 순위를 좌우하지 않게 한다.
  보조로 전체 합계 기준(1 - Σ압축 후 / Σ압축 전, 샘플 크기로 가중)도 보인다.
- 압축 후 토큰이 오히려 늘어난 샘플 수(Samples grown)를 따로 보인다.
- 보존율 = Σ남은 필수 정답 / Σ필수 정답 (정답 단위 집계). 필수 정답을 하나라도 잃은 샘플 수도 보인다.
- 토큰 수 출처(카운터 이름·종류)를 표 제목에 쓴다. 근사치면 Claude 토크나이저가 아니라고 명시한다.
"""

from __future__ import annotations

from collections import defaultdict
from statistics import median

README_START = "<!-- sob:leaderboard:start -->"
README_END = "<!-- sob:leaderboard:end -->"


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.1f}%"


def _reduction(before: int, after: int) -> float | None:
    return None if before == 0 else 1 - after / before


def summarize(rows: list[dict]) -> dict[str, dict]:
    by_tool: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_tool[r["tool"]].append(r)
    return {t: _agg(rs) for t, rs in by_tool.items()}


def _agg(rs: list[dict]) -> dict:
    counter_ids = list(rs[0]["counts_before"])
    out: dict = {"samples": len(rs), "version": rs[0]["tool_version"], "method": rs[0]["method"]}
    for cid in counter_ids:
        b = sum(r["counts_before"][cid] for r in rs)
        a = sum(r["counts_after"][cid] for r in rs)
        per = [x for r in rs if (x := _reduction(r["counts_before"][cid], r["counts_after"][cid])) is not None]
        out[cid] = {"before": b, "after": a, "total": _reduction(b, a), "median": median(per) if per else None,
                    "grown": sum(1 for r in rs if r["counts_after"][cid] > r["counts_before"][cid])}
    req = sum(r["facts_required"] for r in rs)
    out["strict"] = sum(r["strict_found"] for r in rs) / req if req else None
    out["recoverable"] = sum(r["recoverable_found"] for r in rs) / req if req else None
    out["samples_losing_fact"] = sum(1 for r in rs if r["strict_found"] < r["facts_required"])
    out["samples_losing_fact_recoverable"] = sum(1 for r in rs if r["recoverable_found"] < r["facts_required"])
    out["deterministic"] = all(r["deterministic"] for r in rs)
    out["errors"] = sum(1 for r in rs if r.get("error"))
    out["fixture"] = sum(1 for r in rs if r.get("baseline_source") == "fixture")
    out["fixture_differs"] = sum(1 for r in rs if r.get("baseline_source") == "fixture"
                                 and not r.get("baseline_matches_snapshot", True))
    out["passthrough"] = sum(1 for r in rs if (r.get("tool_command") or "").startswith("(passthrough)"))
    return out


def render(rows: list[dict], meta: dict) -> str:
    head = meta["counters"]["headline"]
    secondary = meta["counters"]["secondary"]
    approx = head["kind"] == "approx"
    agg = summarize(rows)
    lines = []
    title = f"Token counts: **{head['label']}**"
    lines.append(title + (" — approximation, not Claude's tokenizer" if approx and "not Claude" not in title else ""))
    lines.append("")
    cols = ["Tool", "Method", "Samples", f"Token reduction, median per sample ({head['name']})",
            "Token reduction, total"]
    cols += [f"{c['label']} reduction (median)" for c in secondary]
    cols += ["Samples grown", "Strict preservation", "Recoverable preservation",
             "Samples losing a required fact", "Deterministic"]
    lines.append("| " + " | ".join(cols) + " |")
    lines.append("|" + "---|" * len(cols))

    def rank(t: str):
        m = agg[t][head["id"]]["median"]
        return (t != "identity", -(m if m is not None else -1e9), t)

    for t in sorted(agg, key=rank):
        a = agg[t]
        h = a[head["id"]]
        cells = [t if t != "identity" else "*identity (no compression)*", a["method"], str(a["samples"]),
                 f"**{_pct(h['median'])}**", _pct(h["total"])]
        cells += [_pct(a[c["id"]]["median"]) for c in secondary]
        cells += [f"{h['grown']} / {a['samples']}", _pct(a["strict"]), _pct(a["recoverable"]),
                  f"{a['samples_losing_fact']} / {a['samples']}",
                  "yes" if a["deterministic"] else "**no**"]
        lines.append("| " + " | ".join(cells) + " |")
    lines.append("")
    notes = [
        "Ranked by the median per-sample token reduction, so a few very large samples do not decide the order. "
        "\"Total\" weights samples by size (1 - Σafter / Σbefore). \"Samples grown\" counts samples whose output "
        "had more tokens after compression than before.",
        f"Corpus: {meta['samples']} samples (digest `{meta['corpus_digest'][:12]}`), "
        f"run{'s' if ', ' in meta['run_id'] else ''} `{meta['run_id']}`, each tool run {meta['repeats']}× "
        "for the determinism check.",
    ]
    if approx:
        notes.append(
            f"Token counts use `{head['id']}`, an open tokenizer used as an **approximation; it is not "
            "Claude's tokenizer**. The Anthropic token counting API was not available for this run. "
            "Reduction ratios are comparable across tools; absolute token counts differ from Claude's.")
    elif head["kind"] == "estimate":
        notes.append(f"Token counts use `{head['id']}` (Anthropic token counting API; documented as an estimate).")
    fx = {t: a for t, a in agg.items() if a["fixture"]}
    if fx:
        notes.append("Fixture tools (" + ", ".join(sorted(fx)) + ") are compared with the raw command output "
                     "of the same fixture run, not with the stored snapshot. Runs whose raw output differed "
                     "from the snapshot: " + ", ".join(f"{t} {a['fixture_differs']}/{a['fixture']}"
                                                         for t, a in sorted(fx.items())) + ".")
    pt = {t: a for t, a in agg.items() if a["passthrough"]}
    if pt:
        notes.append("Hook tools are given each command as the recipe writes it (e.g. `python -m pip install`, "
                     "`npm ls --all`); when the tool's own rewrite rule leaves a command unchanged, its output is "
                     "the raw output. Passthrough samples: " + ", ".join(f"{t} {a['passthrough']}/{a['samples']}"
                                                                     for t, a in sorted(pt.items())) + ".")
    for d in sorted(meta.get("tools", []), key=lambda d: d["name"]):
        if d.get("notes") and d["name"] in agg:
            notes.append(f"{d['name']}: {d['notes']}")
    notes.append("Determinism compares the repeats' outputs with recovery IDs masked: the hex ID inside a pointer "
                 "the tool printed (e.g. `rtk recall <id>`) is usually a hash of the raw output, which contains "
                 "per-run temp paths. Elapsed times (`in 0.24s`, `429ms`) are replaced by `<TIME>` in every output, "
                 "raw and compressed. Token counts and preservation use the unmasked text.")
    notes.append("Strict preservation counts required facts still present in the compressed output. "
                 "Recoverable preservation also counts facts the tool lets an agent get back through a "
                 "pointer in its output, verified at measurement time.")
    notes.append("Any \"subscription usage saved\" figure is an **estimate based on tokens**; Anthropic does "
                 "not publish how subscription limits are calculated.")
    lines += [f"- {n}" for n in notes]
    return "\n".join(lines)


def render_categories(rows: list[dict], meta: dict) -> str:
    head = meta["counters"]["headline"]["id"]
    cats: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in rows:
        cats[(r["tool"], r["category"])].append(r)
    lines = ["| Tool | Output type | Samples | Token reduction (median / total) | Samples grown | Strict | "
             "Recoverable |", "|---|---|---|---|---|---|---|"]
    for (tool, cat), rs in sorted(cats.items()):
        a = _agg(rs)
        lines.append(f"| {tool} | {cat} | {len(rs)} | {_pct(a[head]['median'])} / {_pct(a[head]['total'])} | "
                     f"{a[head]['grown']} | {_pct(a['strict'])} | {_pct(a['recoverable'])} |")
    return "\n".join(lines)


def render_full(rows: list[dict], meta: dict) -> str:
    """README용: 전체 표 + 출력 종류별 표 (한 샘플이 전체를 좌우하지 않는지 보이도록)."""
    return render(rows, meta) + "\n\n**By output type**\n\n" + render_categories(rows, meta)


def update_readme(readme_text: str, table: str) -> str:
    if README_START not in readme_text or README_END not in readme_text:
        raise ValueError("README has no sob leaderboard markers")
    pre, rest = readme_text.split(README_START, 1)
    _, post = rest.split(README_END, 1)
    return (pre + README_START + "\n<!-- generated by `sob corpus report --readme`; do not edit by hand -->\n\n"
            + table + "\n\n" + README_END + post)
