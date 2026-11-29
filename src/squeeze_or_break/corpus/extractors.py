"""`command` 종류 샘플의 정답 추출기.

원칙: 장황한 출력을 파싱하지 않는다. 같은 명령의 구조화 부수 채널(JSON 보고서, NUL 구분 목록, 기계용 한 줄 형식)
이나 레시피가 명시한 값(declared)에서 정답을 뽑는다. 어떤 추출기든 수집기가 "원문에 실제로 있는지"를 다시 확인한다.

추출기 종류 (레시피 `facts:` 항목의 `type`)
- pip-report:  `pip install --report <path>`의 JSON → 설치된 패키지 "이름-버전"
- lines:       보조 명령의 출력(줄 또는 NUL 구분)에서 select 정규식에 맞는 항목 → 경로·일치 줄 등
- eslint-json: `eslint --format json`의 결과 → 규칙 id, 메시지 앞부분, 파일 상대 경로
- tsc:         `tsc --pretty false`의 기계용 줄 `파일(줄,열): error TSxxxx: 메시지` → 위치, 오류 코드, 메시지 앞부분
- npm-ls-json: `npm ls --json` → 최상위 의존성 "이름@버전"
- declared:    레시피가 직접 적은 값 (예: 오류 요약 문장). 원문에 없으면 수집이 멈춘다.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Callable

from .facts import ERROR_PREFIX_CHARS, Fact

Runner = Callable[[list[str]], bytes]  # 보조 명령을 실행해 stdout을 돌려준다 (네트워크 없음)

TSC_LINE = re.compile(r"^(?P<file>[^\s(][^(]*)\((?P<line>\d+),(?P<col>\d+)\): error (?P<code>TS\d+): (?P<msg>.*)$")


def _prefix(text: str) -> str:
    first = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    return first[:ERROR_PREFIX_CHARS].rstrip()


class _Acc:
    def __init__(self) -> None:
        self.facts: list[Fact] = []
        self.seen: set[tuple[str, str]] = set()

    def add(self, kind: str, value: str, match: str = "substring", required: bool = True) -> None:
        value = (value or "").strip()
        if value and (kind, value) not in self.seen:
            self.seen.add((kind, value))
            self.facts.append(Fact(f"{kind}-{len(self.facts):03d}", kind, value, match, required))


def extract(specs: list[dict], *, run: Runner, resolve: Callable[[str], str], repo: Path) -> list[Fact]:
    acc = _Acc()
    for spec in specs:
        t = spec["type"]
        limit = int(spec.get("limit", 1000))
        before = len(acc.facts)
        if t == "pip-report":
            data = json.loads(Path(resolve(spec["path"])).read_text(encoding="utf-8"))
            for item in data.get("install", []):
                md = item.get("metadata", {})
                acc.add("package", f"{md.get('name')}-{md.get('version')}", match="package")
        elif t == "lines":
            raw = run([resolve(a) for a in spec["run"]]).decode("utf-8", errors="replace")
            items = raw.split("\0") if spec.get("sep") == "nul" else raw.splitlines()
            sel = re.compile(spec.get("select", ".*"))
            cap = re.compile(spec["capture"]) if spec.get("capture") else None
            for it in items:
                it = it.strip()
                if it and sel.search(it):
                    if cap is not None:  # 예: grep 줄에서 "경로:줄번호"만
                        m = cap.search(it)
                        if not m:
                            continue
                        it = m.group(1)
                    acc.add(spec.get("kind", "item"), it)
                    if len(acc.facts) - before >= limit:
                        break
        elif t == "eslint-json":
            raw = run([resolve(a) for a in spec["run"]]).decode("utf-8", errors="replace")
            for f in json.loads(raw or "[]"):
                rel = Path(f["filePath"]).resolve()
                try:
                    rel_s = rel.relative_to(repo.resolve()).as_posix()
                except ValueError:
                    rel_s = rel.as_posix()
                if f.get("messages"):
                    acc.add("file", rel_s)
                for m in f.get("messages", []):
                    if m.get("ruleId"):
                        acc.add("rule", m["ruleId"])
                    # eslint 기본 포맷터(stylish)는 메시지 끝의 마침표를 떼고 찍는다 (공백 뒤가 아닌 '.'만)
                    acc.add("error", re.sub(r"([^ ])\.$", r"\1", _prefix(m.get("message", ""))))
                if len(acc.facts) - before >= limit:
                    break
        elif t == "tsc":
            raw = run([resolve(a) for a in spec["run"]]).decode("utf-8", errors="replace")
            for line in raw.splitlines():
                m = TSC_LINE.match(line.strip())
                if m:
                    acc.add("location", f"{m['file']}({m['line']},{m['col']})")
                    acc.add("error_code", m["code"])
                    acc.add("error", _prefix(m["msg"]))
                    if len(acc.facts) - before >= limit:
                        break
        elif t == "npm-ls-json":
            raw = run([resolve(a) for a in spec["run"]]).decode("utf-8", errors="replace")
            data = json.loads(raw or "{}")
            for name, info in sorted((data.get("dependencies") or {}).items()):
                if info.get("version"):
                    acc.add("package", f"{name}@{info['version']}")
                    if len(acc.facts) - before >= limit:
                        break
        elif t == "npm-installed":
            # `npm ci`가 남기는 node_modules/.package-lock.json: 설치된 패키지 수와 deprecated 표시
            lock = json.loads((repo / "node_modules" / ".package-lock.json").read_text(encoding="utf-8"))
            pkgs = {k: v for k, v in lock.get("packages", {}).items() if k}
            acc.add("summary", f"added {len(pkgs)} packages")
            for key, info in sorted(pkgs.items()):
                if info.get("deprecated") and info.get("version"):
                    name = key.split("node_modules/")[-1]
                    acc.add("deprecated", f"{name}@{info['version']}")
                    if len(acc.facts) - before >= limit:
                        break
        elif t == "declared":
            for v in spec["values"]:
                v = v if isinstance(v, dict) else {"value": v}
                acc.add(v.get("kind", "declared"), v["value"], v.get("match", "substring"),
                        v.get("required", True))
        else:
            raise ValueError(f"unknown fact extractor {t!r}")
    return acc.facts
