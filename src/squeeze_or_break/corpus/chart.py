"""README charts (SVG), drawn only from result rows. Never edited by hand (`sob corpus report --readme` writes them).

docs/tradeoff.svg (top of the README): one panel per tool, all on the same axes.
docs/by-type.svg (next to the per-output-type table): a grid of small panels, one row per tool and one column per output
type, on the same axes as the main chart.

In every panel:
- a small translucent dot per sample: x = that sample's token reduction (1 - after / before, headline counter),
  y = that sample's strict preservation (required facts still in the compressed output / required facts of the
  sample). Samples without required facts or without tokens before compression have no point and are counted in
  the caption (METHODOLOGY.md, Charts).
- "×N" next to a point where N >= GROUP_LABEL_MIN samples have exactly the same reduction and preservation (no
  jitter: overlapping dots are only made visible through transparency and this count).
- a large dot for the aggregate of the panel's samples: x = median per-sample reduction, y = facts kept / required
  facts with all facts pooled (the leaderboard figures). It is not the center of the small dots.

Color: each tool has a fixed categorical slot (TOOL_SLOTS; color follows the tool, never its rank). Tools are never
drawn in the same plot area, so only neighboring rows/panels need distinct colors: the four slots do not pass the
color checks as all pairs, only as the neighbors of these layouts (by-type rows in slot order, tradeoff panels in
PANEL_ORDER; evidence/chart-colors/). Each panel and row names its tool in text, so identity never depends on color. Light and dark screens use their own color steps (prefers-color-scheme).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from html import escape

from .report import _agg, _pct, _pct0, summarize

# Categorical slots 1-4 of the default palette (light / dark steps). In light mode, slots 2-4 are darker than the
# palette's steps (#f47230, #00b894, #f2a600 have 2.88, 2.54 and 2.05:1 contrast on white) so that every color reaches
# 3:1 against the light surface; evidence/chart-colors/ checks contrast and the neighboring panels and rows.
LIGHT = ["#257de0", "#d9601a", "#009a7c", "#b07d00"]
DARK = ["#338ced", "#e76624", "#00a888", "#d28e05"]
TOOL_SLOTS = {"headroom": 0, "rtk": 1, "squeez": 2, "tokenjuice": 3}
# Panel order of docs/tradeoff.svg (two columns, filled row by row). Slots 1 and 3 (orange, yellow) fail the color
# checks against each other, so they sit on a diagonal, never side by side or one above the other.
PANEL_ORDER = ["headroom", "rtk", "tokenjuice", "squeez"]
COLS = 2
# Slot pairs that fail the color checks (evidence/chart-colors/output.txt); never placed next to each other.
INCOMPATIBLE = {frozenset({1, 3})}
GROUP_LABEL_MIN = 3
TITLE = "Token reduction vs facts kept, per sample and per tool"
TYPES_TITLE = "By output type: token reduction vs facts kept, per sample"
FONT = 'font-family="-apple-system,Segoe UI,Helvetica,Arial,sans-serif"'


def _slot(tool: str) -> int:
    if tool not in TOOL_SLOTS:
        raise ValueError(f"tool {tool!r} has no color slot in TOOL_SLOTS; assign one (and re-run evidence/chart-colors/)")
    if TOOL_SLOTS[tool] >= len(LIGHT):
        raise ValueError(f"tool {tool!r}: slot {TOOL_SLOTS[tool]} has no color")
    return TOOL_SLOTS[tool]


def sample_point(r: dict, head_id: str) -> tuple[float, float] | None:
    """(reduction, strict preservation) of one row as fractions, or None if the sample has no point."""
    before, after = r["counts_before"][head_id], r["counts_after"][head_id]
    if before == 0 or r["facts_required"] == 0:
        return None
    return 1 - after / before, r["strict_found"] / r["facts_required"]


def _tools(rows: list[dict]) -> list[str]:
    """Tools in slot order (the rows of docs/by-type.svg)."""
    return sorted({r["tool"] for r in rows if r["tool"] != "identity"}, key=lambda t: (_slot(t), t))


def _panel_tools(tools: list[str]) -> list[str]:
    """Tools in PANEL_ORDER (the panels of docs/tradeoff.svg)."""
    missing = [t for t in tools if t not in PANEL_ORDER]
    if missing:
        raise ValueError(f"tools {missing} have no place in PANEL_ORDER (re-run evidence/chart-colors/)")
    return [t for t in PANEL_ORDER if t in tools]


def by_type_neighbors(tools: list[str]) -> list[tuple[int, int]]:
    """Slot pairs of consecutive rows in docs/by-type.svg."""
    slots = [_slot(t) for t in sorted(tools, key=lambda t: (_slot(t), t))]
    return list(zip(slots, slots[1:]))


def tradeoff_neighbors(tools: list[str]) -> list[tuple[int, int]]:
    """Slot pairs of panels that share an edge in docs/tradeoff.svg (COLS columns, filled row by row)."""
    pos = [_slot(t) for t in _panel_tools(tools)]
    pairs = []
    for i, s in enumerate(pos):
        if i + 1 < len(pos) and (i + 1) % COLS:
            pairs.append((s, pos[i + 1]))
        if i + COLS < len(pos):
            pairs.append((s, pos[i + COLS]))
    return pairs


def _check_neighbors(pairs: list[tuple[int, int]], chart: str) -> None:
    bad = [p for p in pairs if frozenset(p) in INCOMPATIBLE]
    if bad:
        raise ValueError(f"{chart}: slots {bad} would sit next to each other; their colors fail the checks "
                         "(evidence/chart-colors/); change the layout")


def _style() -> str:
    css = [".s{fill:var(--surface)}", ".t1{fill:var(--text1)}", ".t2{fill:var(--text2)}",
           ".g{stroke:var(--grid);stroke-width:1}", ".ax{stroke:var(--axis);stroke-width:1}",
           ".fr{fill:none;stroke:var(--grid);stroke-width:1}", ".ring{stroke:var(--surface);stroke-width:2}"]
    light = ["--surface:#ffffff", "--text1:#191919", "--text2:#666666", "--grid:#ececec", "--axis:#b3b3b3"]
    dark = ["--surface:#191919", "--text1:#efefef", "--text2:#9c9c9c", "--grid:#2e2e2e", "--axis:#5c5c5c"]
    light += [f"--c{i}:{c}" for i, c in enumerate(LIGHT)]
    dark += [f"--c{i}:{c}" for i, c in enumerate(DARK)]
    css += [f".c{i}{{fill:var(--c{i})}}" for i in range(len(LIGHT))]
    css += [".d{fill-opacity:.35}"]
    return ("<style>svg{" + ";".join(light) + "}@media (prefers-color-scheme: dark){svg{" + ";".join(dark) + "}}"
            + "".join(css) + "</style>")


def _xlo(rows: list[dict], head_id: str) -> float:
    """Lower end of the x axis (percent): 0, or the next multiple of 50 below the smallest sample reduction."""
    xs = [p[0] * 100 for r in rows if r["tool"] != "identity" and (p := sample_point(r, head_id))]
    lo = min([0.0, *xs])
    return 0.0 if lo >= 0 else -50.0 * (int(-lo // 50) + 1 if -lo % 50 else int(-lo // 50))


class _Panel:
    def __init__(self, x: float, y: float, w: float, h: float, xlo: float):
        self.x0, self.x1, self.y0, self.y1, self.xlo = x, x + w, y + h, y, xlo

    def X(self, v: float) -> float:  # percent
        return self.x0 + (v - self.xlo) / (100 - self.xlo) * (self.x1 - self.x0)

    def Y(self, v: float) -> float:
        return self.y0 - v / 100 * (self.y0 - self.y1)


def _dots(p: _Panel, rows: list[dict], head_id: str, cls: str, r: float, font: int) -> tuple[list[str], int]:
    """Small dots (one per sample, sorted by sample id) and the ×N labels. Returns (svg, samples without a point)."""
    out, pts, skipped = [], [], 0
    for row in sorted(rows, key=lambda q: q["sample_id"]):
        pt = sample_point(row, head_id)
        if pt is None:
            skipped += 1
            continue
        pts.append(pt)
        out.append(f'<circle class="{cls} d" cx="{p.X(pt[0] * 100):.1f}" cy="{p.Y(pt[1] * 100):.1f}" r="{r}"/>')
    for (x, y), n in sorted(Counter(pts).items()):
        if n >= GROUP_LABEL_MIN:
            out.append(f'<text class="t2" x="{p.X(x * 100) + r + 3:.1f}" y="{p.Y(y * 100) - r - 1:.1f}" '
                       f'font-size="{font}">×{n}</text>')
    return out, skipped


def _aggregate(rows: list[dict], head_id: str) -> tuple[float, float] | None:
    a = _agg(rows)
    if a[head_id]["median"] is None or a["strict"] is None:
        return None
    return a[head_id]["median"], a["strict"]


def _skipped_note(skipped: int) -> str:
    return (f" · {skipped} sample(s) without required facts or tokens have no point" if skipped else "")


def render_svg(rows: list[dict], meta: dict) -> str:
    """docs/tradeoff.svg: one panel per tool (two columns), same axes."""
    head = meta["counters"]["headline"]
    head_id = head["id"]
    tools = _tools(rows)
    if not tools:
        raise ValueError("no tool rows to chart")
    _check_neighbors(tradeoff_neighbors(tools), "docs/tradeoff.svg")
    tools = _panel_tools(tools)
    by_tool: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_tool[r["tool"]].append(r)
    agg = summarize(rows)
    xlo = _xlo(rows, head_id)
    W, cols, gap, side = 720, COLS, 24, 24
    pw, ph = (W - 2 * side - gap * (cols - 1)) / cols, 250
    top = 118
    nrows = (len(tools) + cols - 1) // cols
    H = top + nrows * (ph + gap) + 30
    approx = "o200k_base approximation, not Claude's tokenizer" if head["kind"] == "approx" else head["label"]
    xname = "o200k_base approx." if head["kind"] == "approx" else head["name"]

    body, skipped_all = [], 0
    for i, t in enumerate(tools):
        ox, oy = side + (i % cols) * (pw + gap), top + (i // cols) * (ph + gap)
        p = _Panel(ox + 40, oy + 54, pw - 52, ph - 82, xlo)
        cls = f"c{_slot(t)}"
        a, h = agg[t], agg[t][head_id]
        body.append(f'<text class="t1" x="{ox}" y="{oy + 14}" font-size="13" font-weight="600">{escape(t)}</text>')
        body.append(f'<text class="t2" x="{ox}" y="{oy + 30}" font-size="11">large dot: median {_pct0(h["median"])} '
                    f"reduction · {_pct(a['strict'])} of facts kept (pooled)</text>")
        for v in (0, 50, 100):
            body.append(f'<line class="g" x1="{p.x0}" x2="{p.x1}" y1="{p.Y(v):.1f}" y2="{p.Y(v):.1f}"/>')
            body.append(f'<text class="t2" x="{p.x0 - 6}" y="{p.Y(v) + 4:.1f}" font-size="10" '
                        f'text-anchor="end">{v}%</text>')
        v = xlo
        while v <= 100:
            body.append(f'<line class="g" y1="{p.y0}" y2="{p.y1}" x1="{p.X(v):.1f}" x2="{p.X(v):.1f}"/>')
            body.append(f'<text class="t2" x="{p.X(v):.1f}" y="{p.y0 + 15}" font-size="10" '
                        f'text-anchor="middle">{int(v)}%</text>')
            v += 50
        body.append(f'<line class="ax" x1="{p.x0}" x2="{p.x1}" y1="{p.y0}" y2="{p.y0}"/>')
        body.append(f'<line class="ax" x1="{p.X(0):.1f}" x2="{p.X(0):.1f}" y1="{p.y0}" y2="{p.y1}"/>')
        dots, skipped = _dots(p, by_tool[t], head_id, cls, 3, 10)
        skipped_all += skipped
        body += dots
        ag = _aggregate(by_tool[t], head_id)
        if ag is not None:
            cx, cy = p.X(ag[0] * 100), p.Y(ag[1] * 100)
            body.append(f'<circle class="{cls} ring" cx="{cx:.1f}" cy="{cy:.1f}" r="7"/>')
            label = f"{_pct0(ag[0])} · {_pct(ag[1])}"
            anchor, lx = ("end", cx - 11) if cx > p.x1 - 90 else ("start", cx + 11)
            body.append(f'<text class="t1" x="{lx:.1f}" y="{cy + 4:.1f}" font-size="11" font-weight="600" '
                        f'text-anchor="{anchor}">{label}</text>')

    desc = "; ".join(f"{t}: median {_pct0(agg[t][head_id]['median'])} token reduction, "
                     f"{_pct(agg[t]['strict'])} strict preservation (all facts pooled), "
                     f"{len(by_tool[t])} samples" for t in tools)
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H:.0f}" {FONT} '
           'role="img" aria-labelledby="title desc">', _style(),
           f'<title id="title">{TITLE}</title><desc id="desc">{escape(desc)}</desc>',
           f'<rect class="s" width="{W}" height="{H:.0f}" rx="8"/>',
           f'<text class="t1" x="{side}" y="30" font-size="16" font-weight="600">{TITLE}</text>',
           f'<text class="t2" x="{side}" y="50" font-size="12">Small dot: one sample (x: its token reduction; y: share of '
           f"its required facts still in the output). ×N: N samples at exactly that point.</text>",
           f'<text class="t2" x="{side}" y="66" font-size="12">Large dot: median reduction over the samples, and facts '
           f"kept with all facts pooled; it is not the center of the small dots.</text>",
           f'<text class="t2" x="{side}" y="82" font-size="12">{meta["samples"]} samples per tool'
           f"{_skipped_note(skipped_all)} · up and right: fewer tokens, more facts kept</text>",
           f'<text class="t2" x="{side}" y="98" font-size="12">Token counts: {escape(approx)}</text>']
    out += body
    out.append(f'<text class="t1" x="{W / 2:.0f}" y="{H - 12:.0f}" font-size="12" text-anchor="middle">'
               f"x: token reduction ({escape(xname)}) · y: strict preservation</text>")
    out.append("</svg>")
    return "\n".join(out) + "\n"


def _wrap(name: str) -> list[str]:
    if len(name) <= 9 or "-" not in name:
        return [name]
    a, b = name.split("-", 1)
    return [a + "-", b]


def render_types_svg(rows: list[dict], meta: dict) -> str:
    """docs/by-type.svg: rows = tools, columns = output types; each cell is one tool on one output type."""
    head = meta["counters"]["headline"]
    head_id = head["id"]
    tools = _tools(rows)
    cats = sorted({r["category"] for r in rows})
    if not tools or not cats:
        raise ValueError("no rows to chart")
    _check_neighbors(by_type_neighbors(tools), "docs/by-type.svg")
    cell: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in rows:
        cell[(r["tool"], r["category"])].append(r)
    xlo = _xlo(rows, head_id)
    left, cw, gap, top = 92, 64, 6, 132
    W = left + len(cats) * (cw + gap) + 14
    H = top + len(tools) * (cw + gap) + 58
    approx = "o200k_base approximation, not Claude's tokenizer" if head["kind"] == "approx" else head["label"]
    xname = "o200k_base approx." if head["kind"] == "approx" else head["name"]
    body, skipped_all = [], 0
    for j, c in enumerate(cats):
        cx = left + j * (cw + gap) + cw / 2
        for k, part in enumerate(_wrap(c)):
            body.append(f'<text class="t1" x="{cx:.1f}" y="{top - 22 + 12 * k}" font-size="10" '
                        f'text-anchor="middle">{escape(part)}</text>')
    for i, t in enumerate(tools):
        y = top + i * (cw + gap)
        body.append(f'<text class="t1" x="{left - 10}" y="{y + cw / 2 + 4:.1f}" font-size="12" font-weight="600" '
                    f'text-anchor="end">{escape(t)}</text>')
        cls = f"c{_slot(t)}"
        for j, c in enumerate(cats):
            x = left + j * (cw + gap)
            p = _Panel(x + 4, y + 4, cw - 8, cw - 8, xlo)
            body.append(f'<rect class="fr" x="{x}" y="{y}" width="{cw}" height="{cw}" rx="3"/>')
            body.append(f'<line class="g" x1="{p.X(0):.1f}" x2="{p.X(0):.1f}" y1="{p.y0}" y2="{p.y1}"/>')
            rs = cell.get((t, c), [])
            if not rs:
                continue
            dots, skipped = _dots(p, rs, head_id, cls, 2.5, 9)
            skipped_all += skipped
            body += dots
            ag = _aggregate(rs, head_id)
            if ag is not None:
                body.append(f'<circle class="{cls} ring" cx="{p.X(ag[0] * 100):.1f}" cy="{p.Y(ag[1] * 100):.1f}" r="5"/>')
    yb = top + len(tools) * (cw + gap)
    x0 = left
    p0 = _Panel(x0 + 4, top + 4, cw - 8, cw - 8, xlo)
    body.append(f'<text class="t2" x="{x0 - 10}" y="{top + 8}" font-size="9" text-anchor="end">100%</text>')
    body.append(f'<text class="t2" x="{x0 - 10}" y="{top + cw - 1}" font-size="9" text-anchor="end">0%</text>')
    for v in (0, 100):
        body.append(f'<text class="t2" x="{p0.X(v):.1f}" y="{yb + 8}" font-size="9" text-anchor="middle">{v}%</text>')
    desc = (f"Grid of {len(tools)} tools by {len(cats)} output types; each cell shows one dot per sample and a large "
            "dot for the aggregate of that tool on that output type. Numbers are in the table below the chart.")
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" {FONT} '
           'role="img" aria-labelledby="title desc">', _style(),
           f'<title id="title">{TYPES_TITLE}</title><desc id="desc">{escape(desc)}</desc>',
           f'<rect class="s" width="{W}" height="{H}" rx="8"/>',
           f'<text class="t1" x="16" y="28" font-size="15" font-weight="600">{TYPES_TITLE}</text>',
           f'<text class="t2" x="16" y="47" font-size="12">Each cell: one tool on one output type. Small dot: one sample; '
           f"×N: N samples at exactly that point; large dot: median reduction and pooled facts kept.</text>",
           f'<text class="t2" x="16" y="63" font-size="12">Axes as in the chart at the top: x from {int(xlo)}% to '
           f"100% token reduction (vertical line at 0%), y from 0% to 100% of required facts kept"
           f"{_skipped_note(skipped_all)}.</text>",
           f'<text class="t2" x="16" y="79" font-size="12">Token counts: {escape(approx)}. Figures: the table below.</text>']
    out += body
    out.append(f'<text class="t1" x="{left + (W - left) / 2:.0f}" y="{H - 14}" font-size="11" text-anchor="middle">'
               f"x: token reduction ({escape(xname)}) · y: strict preservation</text>")
    out.append("</svg>")
    return "\n".join(out) + "\n"
