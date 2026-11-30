"""정답("반드시 남아야 하는 정보") 스키마와 판정.

판정은 결정적이고 단순한 문자열 규칙만 쓴다 (LLM 판정 없음). 같은 입력이면 어느 PC에서든 같은 결과.

match 종류
- substring: 정규화한 텍스트에 정규화한 값이 들어 있으면 보존
- hash: 값(전체 커밋 해시)의 7자 이상 접두사가 단어로 나타나면 보존 (요약 도구가 짧은 해시를 쓰는 것을 허용)
- package: "이름-버전"을 PEP 503 정규화 이름으로 비교 (pip는 Sphinx를 sphinx로, charset-normalizer를 charset_normalizer로 찍는다)

- 위치("경로:줄", 예 src/a.py:513): substring에 더해, 파일별로 묶은 형태(경로 제목 줄 아래 "513: ...")도 보존으로 본다.
  grep 결과를 파일별로 다시 묶는 도구가 정보를 그대로 남겼는데 형식 때문에 0점이 되지 않게 (중립성).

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


_PKG = re.compile(r"(?<![\w.-])([A-Za-z0-9][A-Za-z0-9._-]*?)-(\d[\w.+!-]*?)(?=[\s,;)]|$)")


def canonical_package(name_version: str) -> str:
    """PEP 503: 이름을 소문자로 바꾸고 -_. 를 - 하나로. 'Sphinx-8.1.3' == 'sphinx-8.1.3'."""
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


# "경로:줄" 정답. 도구가 파일별로 묶어 쓰면 (경로를 제목 줄로 한 번, 그 아래에 "513: ..." 줄) 같은 정보다.
_LOCATION = re.compile(r"^(?P<path>[^\s:]+\.[A-Za-z0-9]+):(?P<line>\d+)$")


def _grouped_location(path: str, line: str, text: str) -> bool:
    """제목 줄(경로만, 뒤에 ':'나 '(…)' 허용)이 있고, 그 아래 다음 제목 전까지 줄번호로 시작하는 줄이 있으면 보존.

    어떤 도구든 같은 규칙이다. 줄번호 줄은 "513:", "513-", "513 " 처럼 숫자 다음에 구분자가 온다.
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
            if raw.strip() and not re.match(r"^\s*(?:L)?\d", raw):  # 다음 제목 (줄번호로 시작하지 않는 줄)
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
