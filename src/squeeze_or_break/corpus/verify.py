"""커밋된 corpus의 불변 조건. `sob corpus verify`, pre-commit hook, 테스트가 같은 함수를 쓴다.

fail-closed: 샘플이 없거나, 이 PC의 식별자 패턴을 못 만들거나, 패턴이 자기 검사를 통과하지 못하면
"통과"가 아니라 PrivacyCheckError를 던진다.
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
    """forbidden: privacy.Pattern 목록 (이 PC의 사용자명·호스트명·홈 경로). 값은 메시지에 넣지 않는다."""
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
    # 수집 컨테이너의 고정 사용자명·호스트명도 자리표시자로 바뀌었어야 한다
    from ..containers import CONTAINER_USER, HOSTNAME
    from ..privacy import Pattern, _word_pattern

    container = [Pattern("container-user", _word_pattern(CONTAINER_USER), f"by {CONTAINER_USER} x"),
                 Pattern("container-host", _word_pattern(HOSTNAME), f"on {HOSTNAME}:")]
    self_test(container)
    forbidden = [*patterns, *container]
    return {s.sample_id: p for s in samples if (p := problems(s, forbidden=forbidden))}


def platforms(root: Path) -> dict[str, list[str]]:
    """수집 플랫폼별 샘플 목록. 한 플랫폼(Docker/Linux)으로 통일하기 전까지 섞여 있을 수 있다."""
    out: dict[str, list[str]] = {}
    for s in load_corpus(Path(root)):
        c = s.meta.get("collector", {})
        key = f"{c.get('platform', '?')}/{c.get('runtime', 'host')}"
        out.setdefault(key, []).append(s.sample_id)
    return out
