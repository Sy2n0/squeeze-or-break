"""Color checks for the README charts (docs/tradeoff.svg, docs/by-type.svg).

Reads the categorical colors and tool slots from squeeze_or_break.corpus.chart and reports, for the light and the dark
steps:
- color distance (OKLab Delta E x 100) between slots with normal vision and under simulated color vision deficiency
  (Machado, Oliveira & Fernandes 2009, severity 1.0: protanopia, deuteranopia, tritanopia), for the pairs of tools
  that are neighbors in each chart layout (rows of docs/by-type.svg in slot order; panels of docs/tradeoff.svg in
  PANEL_ORDER, side by side or one above the other) with all four tools present, and for all pairs of slots (which
  would apply if tools shared one plot area; they never do);
- WCAG contrast ratio of each color against the chart surface.

Thresholds used in the verdicts: CVD distance >= 8 (protan and deutan), normal-vision distance >= 15, contrast >= 3:1
(below 3:1 the chart must label marks in text; every panel and row names its tool).

Usage: uv run python evidence/chart-colors/check.py > evidence/chart-colors/output.txt
"""

from __future__ import annotations

import itertools
import json
import math
from pathlib import Path

from squeeze_or_break.corpus.chart import (COLS, DARK, INCOMPATIBLE, LIGHT, PANEL_ORDER, TOOL_SLOTS, by_type_neighbors,
                                           tradeoff_neighbors)

SURFACE = {"light": "#ffffff", "dark": "#191919"}
MACHADO = {
    "protan": [[0.152286, 1.052583, -0.204868], [0.114503, 0.786281, 0.099216], [-0.003882, -0.048116, 1.051998]],
    "deutan": [[0.367322, 0.860646, -0.227968], [0.280085, 0.672501, 0.047413], [-0.011820, 0.042940, 0.968881]],
    "tritan": [[1.255528, -0.076749, -0.178779], [-0.078411, 0.930809, 0.147602], [0.004733, 0.691367, 0.303900]],
}
CVD_MIN, NORMAL_MIN, CONTRAST_MIN = 8.0, 15.0, 3.0


def _lin(c: float) -> float:
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _rgb(hexcolor: str) -> list[float]:
    h = hexcolor.lstrip("#")
    return [_lin(int(h[i:i + 2], 16) / 255) for i in (0, 2, 4)]


def _oklab(rgb: list[float]) -> tuple[float, float, float]:
    r, g, b = rgb
    l_ = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m_ = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s_ = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b
    l_, m_, s_ = (math.copysign(abs(v) ** (1 / 3), v) for v in (l_, m_, s_))
    return (0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_,
            1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_,
            0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_)


def _sim(rgb: list[float], kind: str | None) -> list[float]:
    if kind is None:
        return rgb
    m = MACHADO[kind]
    return [min(1.0, max(0.0, sum(m[i][j] * rgb[j] for j in range(3)))) for i in range(3)]


def delta_e(a: str, b: str, kind: str | None = None) -> float:
    pa, pb = _oklab(_sim(_rgb(a), kind)), _oklab(_sim(_rgb(b), kind))
    return 100 * math.dist(pa, pb)


def contrast(a: str, b: str) -> float:
    la, lb = (0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2] for c in (_rgb(a), _rgb(b)))
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def _measured_tools() -> list[str]:
    tools = set()
    for f in sorted(Path("results/corpus").glob("*.jsonl")):
        first = f.read_text(encoding="utf-8").splitlines()[0]
        tools.add(json.loads(first)["tool"])
    return sorted(tools - {"identity"})


def row_pairs(tools: list[str]) -> list[tuple[int, int]]:
    return sorted(tuple(sorted(p)) for p in by_type_neighbors(tools))


def panel_pairs(tools: list[str]) -> list[tuple[int, int]]:
    return sorted(tuple(sorted(p)) for p in tradeoff_neighbors(tools))


def report(mode: str, colors: list[str], layouts: dict[str, list[str]]) -> None:
    print(f"== {mode} (surface {SURFACE[mode]}): {', '.join(colors)}")
    checks = []
    for label, tools in layouts.items():
        checks.append((f"{label}: by-type.svg neighboring rows", row_pairs(tools)))
        checks.append((f"{label}: tradeoff.svg neighboring panels", panel_pairs(tools)))
    checks.append(("all pairs (one shared plot area; not used)", list(itertools.combinations(range(len(colors)), 2))))
    for name, pairs in checks:
        worst = {}
        for kind in (None, "protan", "deutan", "tritan"):
            worst[kind] = min((delta_e(colors[i], colors[j], kind), i, j) for i, j in pairs)
        cvd = min(worst["protan"][0], worst["deutan"][0])
        ok = cvd >= CVD_MIN and worst[None][0] >= NORMAL_MIN
        print(f"  {name}: normal {worst[None][0]:.1f} (slots {worst[None][1]}-{worst[None][2]}), "
              f"protan {worst['protan'][0]:.1f}, deutan {worst['deutan'][0]:.1f}, tritan {worst['tritan'][0]:.1f} "
              f"-> {'PASS' if ok else 'FAIL'}")
    for i, c in enumerate(colors):
        r = contrast(c, SURFACE[mode])
        print(f"  slot {i} {c}: contrast {r:.2f}:1{'' if r >= CONTRAST_MIN else ' (below 3:1: tools named in text)'}")


def main() -> None:
    print("tool slots:", ", ".join(f"{t}={s}" for t, s in sorted(TOOL_SLOTS.items(), key=lambda x: x[1])))
    print("panel order of tradeoff.svg:", ", ".join(PANEL_ORDER), f"({COLS} columns)")
    print("slot pairs the chart refuses to place next to each other (INCOMPATIBLE):",
          sorted(tuple(sorted(p)) for p in INCOMPATIBLE))
    layouts = {"measured tools (" + ", ".join(_measured_tools()) + ")": _measured_tools(),
               "all tools with a slot (" + ", ".join(PANEL_ORDER) + ")": list(PANEL_ORDER)}
    for label, tools in layouts.items():
        print(f"{label}: neighbor slot pairs: by-type rows {row_pairs(tools)}, tradeoff panels {panel_pairs(tools)}")
    report("light", LIGHT, layouts)
    report("dark", DARK, layouts)


if __name__ == "__main__":
    main()
