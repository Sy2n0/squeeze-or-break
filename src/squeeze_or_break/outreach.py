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
samples, changed, unchanged, grown, passthrough, losing_fact, nondeterministic, repeats (integers); deterministic (yes/no).
Row fields: tokens_before, tokens_after, bytes_before, bytes_after, facts_required, strict_found, recoverable_found,
repeats, repeats_differing. Formats: pct0, pct1, int, comma.

`sob verify-all` renders every template again and compares it with the draft, and fails if a template has a
measured-looking number outside a placeholder (the patterns of `squeeze_or_break.numbers`).

Review packages (`sob outreach package`): for a tool with a template `<tool>-details.md`, `outreach/<tool>-review.zip`
holds the rendered details as `DETAILS.md`, README.md, METHODOLOGY.md, the images README.md shows (`docs/*.svg`, `docs/banner.png`), the tool's headline run (rows, metadata,
outputs), the identity run (rows, metadata), the tool's parallel-load run from `evidence/` if it has one, the evidence folders and
setup files in `PACKAGES`, the corpus samples of the tool's run, and `SHA256SUMS` for every other file. Files keep
their repository paths, so the paths in `DETAILS.md` are paths inside the zip. `sob verify-all` rebuilds each package
in memory and fails if the zip differs, if a path written in `DETAILS.md` is not in the zip, or if a draft still
contains `<REPO_URL>`.
"""

from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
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
                  "samples": a["samples"], "changed": a["changed"], "unchanged": a["samples"] - a["changed"],
                  "grown": h["grown"],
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


# Per tool: evidence folders and setup files (repository paths) added to its review package.
PACKAGES: dict[str, list[str]] = {
    "rtk": ["evidence/hook-scripts", "evidence/rtk-rewrite", "docker/tools/rtk",
            "src/squeeze_or_break/corpus/compressors.py"],
    "squeez": ["evidence/hook-scripts", "docker/tools/squeez", "src/squeeze_or_break/corpus/compressors.py"],
    "headroom": ["evidence/headroom-offline", "evidence/headroom-source", "evidence/headroom-image-change",
                 "docker/tools/headroom", "src/squeeze_or_break/corpus/headroom_proxy.py"],
    "tokenjuice": ["evidence/tokenjuice-source", "evidence/tool-licenses", "docker/tools/tokenjuice",
                   "src/squeeze_or_break/corpus/compressors.py"],
}
DETAILS_SUFFIX = "-details.md"
SUMS = "SHA256SUMS"
_ZIP_TIME = (1980, 1, 1, 0, 0, 0)
_PATH_PREFIXES = ("results/", "corpus/", "evidence/", "docker/", "src/")
_CODE_SPAN = re.compile(r"`([^`\n]+)`")


def as_committed(data: bytes) -> bytes:
    """File bytes as git stores them under `* text=auto eol=lf` (.gitattributes): CRLF -> LF unless git sees binary.

    The working tree on Windows can hold CRLF copies of LF blobs; a package carries the repository content.
    """
    if b"\0" in data[:8000]:
        return data
    return data.replace(b"\r\n", b"\n")


def package_path(outreach: Path, tool: str) -> Path:
    return outreach / f"{tool}-review.zip"


def _files_under(root: Path, rel: str) -> list[str]:
    p = root / rel
    if p.is_file():
        return [rel]
    if not p.is_dir():
        raise TemplateError(f"package source {rel} does not exist")
    return sorted(f.relative_to(root).as_posix() for f in p.rglob("*")
                  if f.is_file() and "__pycache__" not in f.parts and f.suffix != ".pyc")


def package_contents(root: Path, tool: str, details: str, rows: list[dict], results: Path) -> dict[str, bytes]:
    """Every file of the tool's review package (path inside the zip -> bytes), SHA256SUMS included."""
    if tool not in PACKAGES:
        raise TemplateError(f"no package definition for {tool}")
    tool_rows = [r for r in rows if r["tool"] == tool]
    ident = [r for r in rows if r["tool"] == "identity"]
    if not tool_rows or not ident:
        raise TemplateError(f"package {tool}: no headline rows for {tool} or identity")
    res = results.as_posix().rstrip("/")
    run, ident_run = tool_rows[0]["run_id"], ident[0]["run_id"]
    paths = ["README.md", "METHODOLOGY.md", f"{res}/{run}.jsonl", f"{res}/{run}.meta.json",
             f"{res}/{ident_run}.jsonl", f"{res}/{ident_run}.meta.json"]
    # the images README.md shows, so the README renders in the package as in the repository
    paths += sorted(f.relative_to(root).as_posix() for f in (root / "docs").glob("*.svg"))
    paths += ["docs/banner.png"]
    paths += _files_under(root, f"{res}/{run}/outputs")
    parallel = []
    for f in sorted((root / "evidence" / "parallel-load").glob("*.jsonl")):
        first = f.read_text(encoding="utf-8").splitlines()[0]
        if json.loads(first)["tool"] == tool:
            parallel.append(f)
    if len(parallel) > 1:
        raise TemplateError(f"package {tool}: expected at most one parallel-load run, found {len(parallel)}")
    if parallel:  # tools added after the parallel measurement have none
        pl = parallel[0].relative_to(root).as_posix()
        paths += [pl, pl[: -len(".jsonl")] + ".meta.json"]
        if (root / "evidence" / "parallel-load" / f"{tool}-outputs").is_dir():
            paths += _files_under(root, f"evidence/parallel-load/{tool}-outputs")
    for rel in PACKAGES[tool]:
        paths += _files_under(root, rel)
    for sid in sorted({r["sample_id"] for r in tool_rows}):
        paths += _files_under(root, f"corpus/samples/{sid}")
    files: dict[str, bytes] = {}
    for p in paths:
        if p not in files:
            if not (root / p).is_file():
                raise TemplateError(f"package {tool}: missing file {p}")
            files[p] = as_committed((root / p).read_bytes())
    files["DETAILS.md"] = details.encode("utf-8")
    sums = "".join(f"{hashlib.sha256(files[p]).hexdigest()}  {p}\n" for p in sorted(files))
    files[SUMS] = sums.encode("utf-8")
    return files


def write_package(path: Path, files: dict[str, bytes]) -> None:
    """Deterministic zip: sorted entries, fixed timestamps."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, _ZIP_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, files[name])
    path.write_bytes(buf.getvalue())


def read_package(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as z:
        return {n: z.read(n) for n in z.namelist() if not n.endswith("/")}


def details_paths(details: str, files: dict[str, bytes]) -> list[str]:
    """Paths written in DETAILS.md (code spans starting with a repository folder) that are not in the package."""
    names = set(files)
    missing = []
    for span in _CODE_SPAN.findall(details):
        for word in span.split():
            w = word.rstrip(".,;:)")
            if not w.startswith(_PATH_PREFIXES) or "<" in w or "*" in w or "…" in w:
                continue
            d = w.rstrip("/")
            if d not in names and not any(n.startswith(d + "/") for n in names):
                missing.append(w)
    return sorted(set(missing))


def package_tools(outreach: Path) -> list[str]:
    return sorted(t.name[: -len(DETAILS_SUFFIX)] for t in templates(outreach) if t.name.endswith(DETAILS_SUFFIX))


def build_packages(root: Path, outreach: Path, rows: list[dict], meta: dict, results: Path) -> dict[Path, dict]:
    rendered = render_all(outreach, rows, meta, results)
    out = {}
    for tool in package_tools(outreach):
        details = rendered[outreach / f"{tool}{DETAILS_SUFFIX}"]
        out[package_path(outreach, tool)] = package_contents(root, tool, details, rows, results)
    return out


def verify(outreach: Path, rows: list[dict], meta: dict, results: Path, root: Path = Path(".")) -> tuple[list[str], str]:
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
        elif "<REPO_URL>" in d.read_text(encoding="utf-8"):
            problems.append(f"outreach draft {d.name} still contains <REPO_URL>")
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
    try:
        packages = build_packages(root, outreach, rows, meta, results)
    except TemplateError as e:
        return problems + [f"outreach: {e}"], ""
    for zpath, want in packages.items():
        for p in details_paths(want["DETAILS.md"].decode("utf-8"), want):
            problems.append(f"outreach package {zpath.name}: DETAILS.md names `{p}`, which is not in the package")
        if not zpath.is_file():
            problems.append(f"outreach package {zpath.name} is missing (run `sob outreach package`)")
            continue
        have = read_package(zpath)
        for n in sorted(set(want) | set(have)):
            if n not in have:
                problems.append(f"outreach package {zpath.name}: {n} is missing (run `sob outreach package`)")
            elif n not in want:
                problems.append(f"outreach package {zpath.name}: unexpected file {n} (run `sob outreach package`)")
            elif have[n] != want[n]:
                problems.append(f"outreach package {zpath.name}: {n} differs (run `sob outreach package`)")
    return problems, f"outreach: {len(tpls)} draft(s) and {len(packages)} package(s) checked"
