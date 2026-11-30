"""Measured-looking numbers in hand-written prose (fail-closed check used by `sob verify-all`).

Published numbers must be generated from result files. README.md and METHODOLOGY.md mix generated blocks with
hand-written prose; this module finds numbers in the prose that look like measured values:

- percentages (`12%`, `0.5 %`),
- token or byte counts (`31 tokens`, `87,470 bytes`, `42 approximate tokens`),
- before/after pairs (`31 → 42`),
- fractions and "N of M" counts (`23/53`, `2 of 4`, `two of four`),
- counts of samples, facts, rows, repeats and tools, in digits or words, with up to two
  words in between (`53 samples`, `2 pip samples`, `one pytest sample`, `three tools`).

Dates, versions, hashes, exit codes and other numbers do not match these patterns. A hit outside the generated blocks
fails unless it is covered by an entry of the allow list, which lives in METHODOLOGY.md between ALLOW_START and
ALLOW_END as a table: | `file` | `exact text` | why it is not a measured value |. An entry covers a hit when the
exact text occurs in that file and its occurrence contains the hit. Entries that cover nothing fail too, so the list
cannot go stale.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

ALLOW_START = "<!-- sob:number-allowlist:start -->"
ALLOW_END = "<!-- sob:number-allowlist:end -->"

_NUM = r"(?<![\w.\-/])-?\d[\d,]*(?:\.\d+)?"
# Counts are also written as words ("three tools", "one pytest sample").
_WORD_NUM = (r"(?i:\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|"
             r"sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred|"
             r"dozen|both|single)\b)")
# Counted things. Up to two words may stand between the number and the noun ("2 pip samples", "53 corpus samples").
_COUNTED = r"(?:\s+[A-Za-z][\w`'-]*){0,2}\s+(?:samples?|facts?|rows?|repeats?|tools?)\b"
PATTERNS: dict[str, re.Pattern] = {
    "percent": re.compile(_NUM + r"\s?%"),
    "tokens/bytes": re.compile(_NUM + r"\s+(?:approximate\s+|approx\.\s+)?(?:tokens?|bytes?)\b"),
    "before/after": re.compile(_NUM + r"\s*(?:→|->)\s*-?\d[\d,]*(?:\.\d+)?"),
    "fraction": re.compile(r"(?<![\w.\-/])\d+\s?/\s?\d+(?![\w.\-/])"),
    "n of m": re.compile(r"(?:" + _NUM + "|" + _WORD_NUM + r")\s+of\s+(?:the\s+)?(?:\d+|" + _WORD_NUM + r")\b"),
    "count": re.compile(_NUM + _COUNTED),
    "count (words)": re.compile(_WORD_NUM + _COUNTED),
}

# Generated blocks per file: their numbers come from `sob` commands and are verified by regeneration.
GENERATED = {
    "README.md": [("<!-- sob:leaderboard:start -->", "<!-- sob:leaderboard:end -->"),
                  ("<!-- sob:chart:start -->", "<!-- sob:chart:end -->")],
    "METHODOLOGY.md": [(ALLOW_START, ALLOW_END)],
}


@dataclass(frozen=True)
class Hit:
    file: str
    line: int
    start: int  # offset in the file text
    end: int
    kind: str
    text: str


@dataclass(frozen=True)
class Allow:
    file: str
    text: str
    why: str


def _ranges(text: str, blocks: list[tuple[str, str]]) -> list[tuple[int, int]]:
    out = []
    for start, end in blocks:
        i = 0
        while (a := text.find(start, i)) != -1:
            b = text.find(end, a)
            if b == -1:
                raise ValueError(f"block {start} has no end marker")
            out.append((a, b + len(end)))
            i = b + len(end)
    return out


def scan(file: str, text: str, excluded: list[tuple[int, int]] = ()) -> list[Hit]:
    hits: dict[tuple[int, int], Hit] = {}
    for kind, pat in PATTERNS.items():
        for m in pat.finditer(text):
            if any(a <= m.start() < b for a, b in excluded):
                continue
            key = (m.start(), m.end())
            if key not in hits:
                hits[key] = Hit(file, text.count("\n", 0, m.start()) + 1, m.start(), m.end(), kind, m.group())
    return sorted(hits.values(), key=lambda h: h.start)


def parse_allowlist(methodology: str) -> list[Allow]:
    if ALLOW_START not in methodology or ALLOW_END not in methodology:
        raise ValueError("METHODOLOGY.md has no number allow-list markers")
    block = methodology.split(ALLOW_START, 1)[1].split(ALLOW_END, 1)[0]
    out = []
    for line in block.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) != 3 or not cells[0].startswith("`") or set(cells[0]) <= set("-` "):
            continue  # header, separator or prose
        file, text = cells[0].strip("`"), cells[1]
        if not (text.startswith("`") and text.endswith("`")) or len(text) < 3:
            raise ValueError(f"allow-list entry for {file}: the exact text must be in backticks: {text!r}")
        if not cells[2]:
            raise ValueError(f"allow-list entry {text} in {file} has no reason")
        out.append(Allow(file, text[1:-1], cells[2]))
    return out


def check_prose(root: Path) -> list[str]:
    """Problems for README.md and METHODOLOGY.md: unallowed measured-looking numbers and stale allow-list entries."""
    methodology = (root / "METHODOLOGY.md").read_text(encoding="utf-8")
    allow = parse_allowlist(methodology)
    problems = []
    used: set[Allow] = set()
    for file, blocks in GENERATED.items():
        text = (root / file).read_text(encoding="utf-8")
        spans = {a: [(m.start(), m.end()) for m in re.finditer(re.escape(a.text), text)]
                 for a in allow if a.file == file}
        for a, ss in spans.items():
            if not ss:
                problems.append(f"{file}: allow-list entry `{a.text}` does not occur in the file")
        for h in scan(file, text, _ranges(text, blocks)):
            cover = [a for a, ss in spans.items() if any(s <= h.start and h.end <= e for s, e in ss)]
            if cover:
                used.update(cover)
            else:
                problems.append(f"{file}:{h.line}: measured-looking number `{h.text}` ({h.kind}) outside a generated "
                                f"block; generate it or add it to the allow list in METHODOLOGY.md")
    for a in allow:
        if a.file not in GENERATED:
            problems.append(f"allow-list entry for {a.file}: only {', '.join(GENERATED)} are checked")
        elif a not in used and not any(p.startswith(f"{a.file}: allow-list entry `{a.text}`") for p in problems):
            problems.append(f"{a.file}: allow-list entry `{a.text}` covers no number; remove it")
    return problems
