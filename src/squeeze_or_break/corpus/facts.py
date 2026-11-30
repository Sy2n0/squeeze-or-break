"""Schema and matching of facts ("information that must survive").

Matching uses only deterministic, simple string rules (no LLM judge), so the same input always gives the same result.

Match types
- substring: kept if the normalized value appears in the normalized text
- hash: kept if a prefix of 7+ characters of the value (full commit hash) appears as a word (summarizers may use short hashes)
- package: compares "name-version" with PEP 503 normalized names (pip prints Sphinx as sphinx, charset-normalizer as charset_normalizer)

- location ("path:line", e.g. src/a.py:513): besides substring, the grouped-by-file form ("513: ..." under a path heading) also counts.
  A tool that regroups grep results by file keeps the information and must not score 0 because of the format (neutrality).

Normalization (for matching only; stored text is unchanged): path separator \\ -> /, runs of whitespace -> one space.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

_WS = re.compile(r"\s+")
_HEX = re.compile(r"(?<![0-9a-z_])[0-9a-f]{7,40}(?![0-9a-z_])")  # applied to lowercased text

# Error facts use only the start of the first line, so tools that cut long lines can still keep the essentials (exception type, start).
ERROR_PREFIX_CHARS = 80


def normalize(text: str) -> str:
    return _WS.sub(" ", text.replace("\\", "/")).strip()


@dataclass(frozen=True)
class Fact:
    id: str
    kind: str  # test_id, error, location, commit_hash, commit_subject, changed_file, changed_line, ...
    value: str
    match: str = "substring"  # substring | hash
    required: bool = True

    def to_dict(self) -> dict:
        return asdict(self)


_PKG = re.compile(r"(?<![\w.-])([A-Za-z0-9][A-Za-z0-9._-]*?)-(\d[\w.+!-]*?)(?=[\s,;)]|$)")


def canonical_package(name_version: str) -> str:
    """PEP 503: lowercase the name and collapse -_. into a single -. 'Sphinx-8.1.3' == 'sphinx-8.1.3'."""
    name, _, version = name_version.rpartition("-")
    return re.sub(r"[-_.]+", "-", name).lower() + "-" + version


def fact_found(fact: Fact, text: str, *, normalized: str | None = None) -> bool:
    if fact.match == "package":
        want = canonical_package(fact.value)
        return any(canonical_package(f"{n}-{v}") == want for n, v in _PKG.findall(text))
    if fact.match == "hash":
        v = fact.value.lower()
        return any(v.startswith(w) for w in _HEX.findall(text.lower()))
    norm = normalized if normalized is not None else normalize(text)
    if normalize(fact.value) in norm:
        return True
    m = _LOCATION.match(fact.value)
    return bool(m) and _grouped_location(m.group("path"), m.group("line"), text)


# "path:line" facts. When a tool groups by file (the path once as a heading, then "513: ..." lines), it is the same information.
_LOCATION = re.compile(r"^(?P<path>[^\s:]+\.[A-Za-z0-9]+):(?P<line>\d+)$")


def _grouped_location(path: str, line: str, text: str) -> bool:
    """Kept if there is a heading line (path only, optionally followed by ':' or '(...)') and, before the next heading, a line starting with the line number.

    Same rule for every tool. The numbered line has a separator after the number, as in "513:", "513-", "513 ".
    """
    path = path.replace("\\", "/")
    header = re.compile(rf"^\s*{re.escape(path)}\s*(?:\([^)]*\))?\s*:?\s*$")
    numbered = re.compile(rf"^\s*(?:L)?{line}(?:[:\-\s]|$)")
    in_block = False
    for raw in text.replace("\\", "/").splitlines():
        if header.match(raw):
            in_block = True
            continue
        if in_block:
            if numbered.match(raw):
                return True
            if raw.strip() and not re.match(r"^\s*(?:L)?\d", raw):  # next heading (a line not starting with a line number)
                in_block = header.match(raw) is not None
    return False


@dataclass
class Preservation:
    found: int
    total: int
    missing: list[str]

    @property
    def rate(self) -> float | None:
        return self.found / self.total if self.total else None


def preservation(facts: list[Fact], texts: list[str], *, required_only: bool = True) -> Preservation:
    """A fact is kept if it is in any of texts (recoverable preservation is computed by adding the recovered texts)."""
    pool = [f for f in facts if f.required or not required_only]
    norms = [normalize(t) for t in texts]
    missing = []
    for f in pool:
        if not any(fact_found(f, t, normalized=n) for t, n in zip(texts, norms)):
            missing.append(f.id)
    return Preservation(len(pool) - len(missing), len(pool), missing)


def short_error(message: str) -> str:
    first = (message or "").strip().splitlines()[0] if (message or "").strip() else ""
    return first[:ERROR_PREFIX_CHARS].rstrip()
