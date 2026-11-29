"""커밋된 corpus의 불변 조건. `sob corpus verify`와 테스트가 같은 함수를 쓴다."""

from __future__ import annotations

import getpass
import re
from pathlib import Path

from .collect import Sample, load_corpus, sha256_text
from .facts import fact_found, normalize
from .scrub import EMAIL_RE

GIT_PERSON_LINE = re.compile(r"^(Author|Commit|Merge):?\s+(.*)$", re.MULTILINE)
ALLOWED_PERSON = {"<AUTHOR> <EMAIL>", "<AUTHOR> <<EMAIL>>"}


def problems(sample: Sample, *, extra_forbidden: tuple[str, ...] = ()) -> list[str]:
    out: list[str] = []
    text = sample.output
    blobs = {"output": text, "facts": "\n".join(f.value for f in sample.facts),
             "meta": str(sample.meta)}
    for where, blob in blobs.items():
        for m in EMAIL_RE.finditer(blob):
            out.append(f"{where}: email-like string {m.group(0)!r}")
        for word in extra_forbidden:
            if word and re.search(rf"(?<![\w.-]){re.escape(word)}(?![\w-])", blob, re.IGNORECASE):
                out.append(f"{where}: forbidden string {word!r}")
    if sample.meta.get("kind", "").startswith("git"):
        for m in GIT_PERSON_LINE.finditer(text):
            if m.group(1) == "Merge":
                continue
            if m.group(2).strip() not in ALLOWED_PERSON:
                out.append(f"output: git {m.group(1)} line not scrubbed: {m.group(0)!r}")
        for trailer in re.finditer(r"(?im)^\s*(Co-authored-by|Signed-off-by):\s*(.+)$", text):
            if trailer.group(2).strip() not in ALLOWED_PERSON:
                out.append(f"output: trailer not scrubbed: {trailer.group(0).strip()!r}")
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


def verify_corpus(root: Path) -> dict[str, list[str]]:
    user = getpass.getuser()
    forbidden = (user,) if user and len(user) >= 3 else ()
    return {s.sample_id: p for s in load_corpus(root) if (p := problems(s, extra_forbidden=forbidden))}
