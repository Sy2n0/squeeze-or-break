"""Invariants of the committed corpus. `sob corpus verify`, the pre-commit hook and the tests use the same function.

fail-closed: if there are no samples, the identifier patterns for this machine cannot be built, or a pattern fails its self-check,
PrivacyCheckError is raised instead of passing.
"""

from __future__ import annotations

import re
from pathlib import Path

from .collect import Sample, load_corpus, sha256_text
from .facts import fact_found, normalize
from .scrub import EMAIL_RE

GIT_PERSON_LINE = re.compile(r"^(Author|Commit|Merge):?\s+(.*)$", re.MULTILINE)
ALLOWED_PERSON = {"<AUTHOR> <EMAIL>", "<AUTHOR> <<EMAIL>>"}


def problems(sample: Sample, *, forbidden: list | tuple = ()) -> list[str]:
    """forbidden: list of privacy.Pattern (this machine's user name, host name, home path). Values never go into messages."""
    out: list[str] = []
    text = sample.output
    blobs = {"output": text, "facts": "\n".join(f.value for f in sample.facts),
             "meta": str(sample.meta)}
    for where, blob in blobs.items():
        if EMAIL_RE.search(blob):
            out.append(f"{where}: email-like string")
        for p in forbidden:
            if p.regex.search(blob):
                out.append(f"{where}: machine identifier ({p.label})")
    if sample.meta.get("kind", "").startswith("git"):
        for m in GIT_PERSON_LINE.finditer(text):
            if m.group(1) == "Merge":
                continue
            if m.group(2).strip() not in ALLOWED_PERSON:
                out.append(f"output: git {m.group(1)} line not scrubbed")
        for trailer in re.finditer(r"(?im)^\s*(Co-authored-by|Signed-off-by):\s*(.+)$", text):
            if trailer.group(2).strip() not in ALLOWED_PERSON:
                out.append("output: trailer not scrubbed")
    if sha256_text(text) != sample.meta.get("output_sha256"):
        out.append("output.txt does not match meta.output_sha256")
    if "\r" in text:
        out.append("output contains CR (must be LF-normalized)")
    norm = normalize(text)
    missing = [f.id for f in sample.facts if not fact_found(f, text, normalized=norm)]
    if missing:
        out.append(f"facts missing from raw output: {missing[:5]}")
    if not any(f.required for f in sample.facts):
        out.append("no required facts")
    return out


def verify_corpus(root: Path, *, patterns: list | None = None) -> dict[str, list[str]]:
    from ..privacy import PrivacyCheckError, machine_patterns, self_test

    root = Path(root)
    if not root.is_dir():
        raise PrivacyCheckError(f"corpus directory not found: {root}")
    samples = load_corpus(root)
    if not samples:
        raise PrivacyCheckError(f"no samples in {root}; refusing to report 'clean'")
    patterns = machine_patterns() if patterns is None else patterns
    self_test(patterns)
    # the fixed user name and host name of the collection container must also have been replaced by placeholders
    from ..containers import CONTAINER_USER, HOSTNAME
    from ..privacy import Pattern, _word_pattern

    container = [Pattern("container-user", _word_pattern(CONTAINER_USER), f"by {CONTAINER_USER} x"),
                 Pattern("container-host", _word_pattern(HOSTNAME), f"on {HOSTNAME}:")]
    self_test(container)
    forbidden = [*patterns, *container]
    return {s.sample_id: p for s in samples if (p := problems(s, forbidden=forbidden))}


def platforms(root: Path) -> dict[str, list[str]]:
    """Samples per collection platform. They can be mixed until everything is collected on one platform (Docker/Linux)."""
    out: dict[str, list[str]] = {}
    for s in load_corpus(Path(root)):
        c = s.meta.get("collector", {})
        key = f"{c.get('platform', '?')}/{c.get('runtime', 'host')}"
        out.setdefault(key, []).append(s.sample_id)
    return out
