"""Scatter plot (SVG) at the top of the README: x = median token reduction, y = strict preservation, one labeled point per tool.

Drawn only from result data (the combined measurement runs). Never edited by hand (`sob corpus report --readme` writes docs/tradeoff.svg).
Two measurements per tool on this corpus, not a ranking.

Color: tools get fixed-order categorical colors (slots 1-3 by name; a scatter plot validates all pairs only up to 3),
identity (no compression) is a gray reference point. Text always uses text colors, and each point is labeled directly.
Light and dark screens each use their own color steps (prefers-color-scheme).
"""

from __future__ import annotations

from html import escape

from .report import summarize

W, H = 720, 440
M = {"l": 64, "r": 28, "t": 80, "b": 64}
# Categorical colors (slots 1-3 of the default palette). With 4 or more the scatter all-pairs validation limit is exceeded, so it stops.
LIGHT = ["#257de0", "#f47230", "#00b894"]
DARK = ["#338ced", "#e76624", "#00a888"]
# x is a median over samples; y is not a median: facts kept / required facts, summed over all samples
TITLE = "Token reduction (median per sample) vs facts kept (all facts pooled)"


def _scale(v: float, lo: float, hi: float, a: float, b: float) -> float:
    return a + (v - lo) / (hi - lo) * (b - a)


def render_svg(rows: list[dict], meta: dict) -> str:
    head = meta["counters"]["headline"]
    agg = summarize(rows)
    tools = sorted(t for t in agg if t != "identity")
    if len(tools) > len(LIGHT):
        raise ValueError(f"{len(tools)} tools: the scatter palette validates only {len(LIGHT)} series; "
                         "facet the chart before adding more")
    from .report import _pct, _pct0

    pts = []
    xlab: dict[str, str] = {}  # labels: whole-percent reduction (METHODOLOGY.md, Precision), one-decimal preservation
    ylab: dict[str, str] = {}
    for t in ["identity", *tools] if "identity" in agg else tools:
        a = agg[t]
        x = (a[head["id"]]["median"] or 0.0) * 100
        y = (a["strict"] or 0.0) * 100
        pts.append((t, x, y))
        xlab[t], ylab[t] = _pct0(a[head["id"]]["median"] or 0.0), _pct(a["strict"] or 0.0)
    xlo = min(-10.0, min(p[1] for p in pts) - 5)
    xlo = float(int(xlo // 10) * 10)
    x0, x1, y0, y1 = M["l"], W - M["r"], H - M["b"], M["t"]
    X = lambda v: _scale(v, xlo, 100, x0, x1)  # noqa: E731
    Y = lambda v: _scale(v, 0, 100, y0, y1)  # noqa: E731

    css = [".s{fill:var(--surface)}", ".t1{fill:var(--text1)}", ".t2{fill:var(--text2)}",
           ".g{stroke:var(--grid);stroke-width:1}", ".ax{stroke:var(--axis);stroke-width:1}",
           ".ring{stroke:var(--surface);stroke-width:2}", ".ref{fill:var(--ref)}"]
    light = ["--surface:#ffffff", "--text1:#191919", "--text2:#666666", "--grid:#ececec", "--axis:#b3b3b3",
             "--ref:#8c8c8c"] + [f"--c{i}:{c}" for i, c in enumerate(LIGHT)]
    dark = ["--surface:#191919", "--text1:#efefef", "--text2:#9c9c9c", "--grid:#2e2e2e", "--axis:#5c5c5c",
            "--ref:#8c8c8c"] + [f"--c{i}:{c}" for i, c in enumerate(DARK)]
    css += [f".c{i}{{fill:var(--c{i})}}" for i in range(len(LIGHT))]
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" width="{W}" height="{H}" '
           'font-family="-apple-system,Segoe UI,Helvetica,Arial,sans-serif" role="img" '
           'aria-labelledby="title desc">',
           "<style>svg{" + ";".join(light) + "}@media (prefers-color-scheme: dark){svg{" + ";".join(dark) + "}}"
           + "".join(css) + "</style>"]
    approx = "o200k_base approximation, not Claude's tokenizer" if head["kind"] == "approx" else head["label"]
    desc = "; ".join(f"{t}: {xlab[t]} median token reduction, {ylab[t]} strict preservation (all facts pooled)"
                     for t, x, y in pts)
    out += [f"<title id=\"title\">{TITLE}</title><desc id=\"desc\">{escape(desc)}</desc>",
            f'<rect class="s" width="{W}" height="{H}" rx="8"/>',
            f'<text class="t1" x="{x0}" y="28" font-size="16" font-weight="600">{TITLE}</text>',
            f'<text class="t2" x="{x0}" y="46" font-size="12">{meta["samples"]} samples · strict preservation = '
            "required facts still in the compressed output, summed over all samples</text>",
            f'<text class="t2" x="{x0}" y="61" font-size="12">Token counts: {escape(approx)}</text>']
    for v in range(0, 101, 25):  # y grid
        out.append(f'<line class="g" x1="{x0}" x2="{x1}" y1="{Y(v):.1f}" y2="{Y(v):.1f}"/>')
        out.append(f'<text class="t2" x="{x0 - 8}" y="{Y(v) + 4:.1f}" font-size="11" text-anchor="end">{v}%</text>')
    step = 20
    v = -((-xlo) // step) * step if xlo < 0 else 0.0  # ticks aligned to 0 (the first multiple of 20 at or above xlo)
    while v <= 100:  # x grid
        out.append(f'<line class="g" y1="{y0}" y2="{y1}" x1="{X(v):.1f}" x2="{X(v):.1f}"/>')
        out.append(f'<text class="t2" x="{X(v):.1f}" y="{y0 + 18}" font-size="11" text-anchor="middle">{int(round(v))}%</text>')
        v += step
    out += [f'<line class="ax" x1="{x0}" x2="{x1}" y1="{y0}" y2="{y0}"/>',
            f'<line class="ax" x1="{X(0):.1f}" x2="{X(0):.1f}" y1="{y0}" y2="{y1}"/>',
            f'<text class="t1" x="{(x0 + x1) / 2:.0f}" y="{H - 18}" font-size="12" text-anchor="middle">'
            f"Token reduction, median per sample ({'o200k_base approx.' if head['kind'] == 'approx' else head['name']}) →</text>",
            f'<text class="t1" transform="translate(18 {(y0 + y1) / 2:.0f}) rotate(-90)" font-size="12" '
            'text-anchor="middle">Strict preservation, all facts pooled →</text>',
            f'<text class="t2" x="{x1 - 6}" y="{y1 + 16}" font-size="11" text-anchor="end">'
            "up and right: fewer tokens, more facts kept</text>"]
    # points and labels (labels that would overlap are pushed down)
    placed: list[float] = []
    for t, x, y in sorted(pts, key=lambda p: -p[2]):
        cx, cy = X(x), Y(y)
        ly = cy + 4
        for _ in range(20):
            if all(abs(ly - p) >= 15 for p in placed):
                break
            ly += 15
        placed.append(ly)
        cls = "ref" if t == "identity" else f"c{tools.index(t)}"
        label = "identity (no compression)" if t == "identity" else t
        anchor, lx = ("end", cx - 12) if cx > x1 - 160 else ("start", cx + 12)
        out.append(f'<circle class="{cls} ring" cx="{cx:.1f}" cy="{cy:.1f}" r="6"/>')
        if abs(ly - (cy + 4)) > 1:
            out.append(f'<line class="ax" x1="{cx:.1f}" y1="{cy:.1f}" x2="{lx - (4 if anchor == "start" else -4):.1f}" '
                       f'y2="{ly - 4:.1f}"/>')
        out.append(f'<text class="t1" x="{lx:.1f}" y="{ly:.1f}" font-size="12" text-anchor="{anchor}">'
                   f"{escape(label)} <tspan class=\"t2\">{xlab[t]} · {ylab[t]}</tspan></text>")
    out.append("</svg>")
    return "\n".join(out) + "\n"
