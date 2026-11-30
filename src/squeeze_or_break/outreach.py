"""`sob outreach render`: maintainer-review drafts whose numbers come from the result files.

Drafts are local only (outreach/ is gitignored; the user posts them). A template `outreach/templates/<name>.md`
holds the prose; every number in it is a placeholder, rendered from the headline runs into `outreach/<name>.md`:

    {{ tool <tool> <metric> [| <format>] }}              whole corpus, one tool
    {{ cat <tool> <category> <metric> [| <format>] }}    one output type
    {{ sample <tool> <sample_id> <field> [| <format>] }} one result row
    {{ file_bytes <tool> <sample_id> <file> [| <format>] }}  size of a committed output file
    {{ run <tool> }}                                     run id of the tool's headline run
    {{ corpus samples }}                                 number of samples

Metrics: median, total, median_changed, bytes_median, coverage, strict, recoverable (fractions, default format pct1);
samples, changed, grown, passthrough, losing_fact, nondeterministic, repeats (integers); deterministic (yes/no).
Row fields: tokens_before, tokens_after, bytes_before, bytes_after, facts_required, strict_found, recoverable_found,
repeats, repeats_differing. Formats: pct0, pct1, int, comma.

`sob verify-all` renders every template again and compares it with the draft, and fails if a template has a
measured-looking number outside a placeholder (the patterns of `squeeze_or_break.numbers`).
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

from .numbers import scan

PLACEHOLDER = re.compile(r"\{\{\s*(.*?)\s*\}\}")


class TemplateError(ValueError):
    pass


def _fmt(value, fmt: str | None) -> str:
    from .corpus.report import _pct, _pct0

    if isinstance(value, bool):
        if fmt:
            raise TemplateError(f"format {fmt} does not apply to yes/no")
        return "yes" if value else "no"
    if isinstance(value, str):
        return value
    if isinstance(value, float) or value is None:
        fmt = fmt or "pct1"
        if fmt == "pct1":
            return _pct(value)
        if fmt == "pct0":
            return _pct0(value)
        raise TemplateError(f"format {fmt} does not apply to a fraction")
    fmt = fmt or "int"
    if fmt == "int":
        return str(value)
    if fmt == "comma":
        return f"{value:,}"
    raise TemplateError(f"format {fmt} does not apply to an integer")


class Context:
    def __init__(self, rows: list[dict], meta: dict, results: Path):
        from .corpus.report import _agg

        self.rows, self.meta, self.results = rows, meta, results
        self.head = meta["counters"]["headline"]["id"]
        self.bytes_id = next((c["id"] for c in meta["counters"]["secondary"] if c["id"] == "utf8-bytes"), None)
        by_tool, by_cat = defaultdict(list), defaultdict(list)
        for r in rows:
            by_tool[r["tool"]].append(r)
            by_cat[(r["tool"], r["category"])].append(r)
        self.by_tool = by_tool
        self.agg = {t: _agg(rs) for t, rs in by_tool.items()}
        self.cat = {k: _agg(rs) for k, rs in by_cat.items()}
        self.cat_rows = by_cat

    def _metric(self, a: dict, rs: list[dict], metric: str):
        h = a[self.head]
        simple = {"median": h["median"], "total": h["total"], "median_changed": h["median_changed"],
                  "coverage": a["changed"] / a["samples"], "strict": a["strict"], "recoverable": a["recoverable"],
                  "samples": a["samples"], "changed": a["changed"], "grown": h["grown"],
                  "passthrough": a["passthrough"], "losing_fact": a["samples_losing_fact"],
                  "nondeterministic": sum(1 for r in rs if not r["deterministic"]),
                  "deterministic": a["deterministic"], "repeats": self.meta["repeats"]}
        if metric == "bytes_median":
            if self.bytes_id is None:
                raise TemplateError("no utf8-bytes counter in this run")
            return a[self.bytes_id]["median"]
        if metric not in simple:
            raise TemplateError(f"unknown metric {metric}")
        return simple[metric]

    def _row(self, tool: str, sample_id: str) -> dict:
        for r in self.by_tool.get(tool, []):
            if r["sample_id"] == sample_id:
                return r
        raise TemplateError(f"no row for {tool} {sample_id}")

    def value(self, expr: str):
        words = expr.split()
        if not words:
            raise TemplateError("empty placeholder")
        kind, args = words[0], words[1:]
        if kind == "tool" and len(args) == 2:
            if args[0] not in self.agg:
                raise TemplateError(f"unknown tool {args[0]}")
            return self._metric(self.agg[args[0]], self.by_tool[args[0]], args[1])
        if kind == "cat" and len(args) == 3:
            key = (args[0], args[1])
            if key not in self.cat:
                raise TemplateError(f"no rows for {args[0]} {args[1]}")
            return self._metric(self.cat[key], self.cat_rows[key], args[2])
        if kind == "sample" and len(args) == 3:
            r = self._row(args[0], args[1])
            fields = {"tokens_before": r["counts_before"][self.head], "tokens_after": r["counts_after"][self.head],
                      "facts_required": r["facts_required"], "strict_found": r["strict_found"],
                      "recoverable_found": r["recoverable_found"], "repeats": r["repeats"],
                      "repeats_differing": sum(1 for m in r.get("repeat_sha256_masked", [])[1:]
                                               if m != r["repeat_sha256_masked"][0])}
            if self.bytes_id:
                fields["bytes_before"] = r["counts_before"][self.bytes_id]
                fields["bytes_after"] = r["counts_after"][self.bytes_id]
            if args[2] not in fields:
                raise TemplateError(f"unknown row field {args[2]}")
            return fields[args[2]]
        if kind == "file_bytes" and len(args) == 3:
            from .corpus.measure import outputs_dir

            r = self._row(args[0], args[1])
            p = outputs_dir(self.results, r["run_id"]) / args[1] / args[2]
            if not p.is_file() or "/" in args[2] or "\\" in args[2]:
                raise TemplateError(f"no committed output {p.as_posix()}")
            return p.stat().st_size
        if kind == "run" and len(args) == 1:
            if args[0] not in self.by_tool:
                raise TemplateError(f"unknown tool {args[0]}")
            return self.by_tool[args[0]][0]["run_id"]
        if expr.split() == ["corpus", "samples"]:
            return self.meta["samples"]
        raise TemplateError(f"cannot read placeholder {{{{ {expr} }}}}")


def render_template(template: str, ctx: Context) -> str:
    def sub(m: re.Match) -> str:
        expr, _, fmt = m.group(1).partition("|")
        return _fmt(ctx.value(expr.strip()), fmt.strip() or None)

    return PLACEHOLDER.sub(sub, template)


def template_numbers(name: str, template: str) -> list[str]:
    """Measured-looking numbers written by hand in a template (outside placeholders); there is no allow list."""
    blank = PLACEHOLDER.sub(lambda m: " " * len(m.group()), template)
    return [f"outreach template {name}:{h.line}: number `{h.text}` ({h.kind}) outside a placeholder"
            for h in scan(name, blank)]


def templates(outreach: Path) -> list[Path]:
    return sorted((outreach / "templates").glob("*.md"))


def render_all(outreach: Path, rows: list[dict], meta: dict, results: Path) -> dict[Path, str]:
    ctx = Context(rows, meta, results)
    return {outreach / t.name: render_template(t.read_text(encoding="utf-8"), ctx) for t in templates(outreach)}


def verify(outreach: Path, rows: list[dict], meta: dict, results: Path) -> tuple[list[str], str]:
    """(problems, status). Drafts are local, so a missing outreach directory is skipped and reported as such."""
    if not outreach.is_dir():
        return [], "outreach: no local drafts (skipped)"
    tpls = templates(outreach)
    drafts = sorted(p for p in outreach.glob("*.md"))
    problems = []
    names = {t.name for t in tpls}
    for d in drafts:
        if d.name not in names:
            problems.append(f"outreach draft {d.name} has no template; numbers in it are not generated")
    for t in tpls:
        problems += template_numbers(t.name, t.read_text(encoding="utf-8"))
    try:
        rendered = render_all(outreach, rows, meta, results)
    except TemplateError as e:
        return problems + [f"outreach: {e}"], ""
    for path, text in rendered.items():
        if not path.is_file():
            problems.append(f"outreach draft {path.name} is missing (run `sob outreach render`)")
        elif path.read_text(encoding="utf-8") != text:
            problems.append(f"outreach draft {path.name} differs from its rendered template (run `sob outreach render`)")
    return problems, f"outreach: {len(tpls)} draft(s) checked"
