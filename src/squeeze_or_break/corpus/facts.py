"""정답("반드시 남아야 하는 정보") 스키마와 판정.

판정은 결정적이고 단순한 문자열 규칙만 쓴다 (LLM 판정 없음). 같은 입력이면 어느 PC에서든 같은 결과.

match 종류
- substring: 정규화한 텍스트에 정규화한 값이 들어 있으면 보존
- hash: 값(전체 커밋 해시)의 7자 이상 접두사가 단어로 나타나면 보존 (요약 도구가 짧은 해시를 쓰는 것을 허용)

정규화(판정용, 저장본은 그대로): 경로 구분자 \\ → /, 연속 공백 → 공백 하나.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass

_WS = re.compile(r"\s+")
_HEX = re.compile(r"(?<![0-9a-z_])[0-9a-f]{7,40}(?![0-9a-z_])")  # 소문자화한 텍스트에 적용

# 에러 메시지 정답은 첫 줄의 앞부분만 쓴다. 긴 줄을 자르는 도구도 핵심(예외 타입·앞부분)은 남길 수 있게.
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


def fact_found(fact: Fact, text: str, *, normalized: str | None = None) -> bool:
    if fact.match == "hash":
        v = fact.value.lower()
        return any(v.startswith(w) for w in _HEX.findall(text.lower()))
    norm = normalized if normalized is not None else normalize(text)
    return normalize(fact.value) in norm


@dataclass
class Preservation:
    found: int
    total: int
    missing: list[str]

    @property
    def rate(self) -> float | None:
        return self.found / self.total if self.total else None


def preservation(facts: list[Fact], texts: list[str], *, required_only: bool = True) -> Preservation:
    """texts 중 어느 하나에라도 있으면 보존으로 본다 (복구 가능 보존율은 복구한 텍스트를 더해 부른다)."""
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
