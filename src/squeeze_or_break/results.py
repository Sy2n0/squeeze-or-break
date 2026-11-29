"""결과 스키마와 저장.

- 실행 한 건 = JSONL 한 줄 (`RunResult`)
- 한 번의 `sob run` 호출 = `run_id` 하나. 재현 정보는 `<run_id>.meta.json`에 따로 둔다.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import MISSING, asdict, dataclass, field, fields
from pathlib import Path
from typing import Any, Iterable


@dataclass
class RunResult:
    run_id: str
    timestamp: str
    tool: str
    tool_version: str
    agent: str
    agent_version: str
    model: str
    suite: str
    task_id: str
    repeat: int
    passed: bool
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    api_requests: int = 0
    cost_usd: float | None = 0.0  # None: 가격을 매길 수 없는 요청이 섞임 (meter 경고 참조)
    wall_time_s: float = 0.0
    error: str | None = None
    warnings: list[str] = field(default_factory=list)
    num_turns: int | None = None
    terminal_reason: str | None = None  # 에이전트 종료 사유 (max_turns, sob_timeout 등)
    permission_denials: int = 0  # 허용 목록 밖이라 거부된 도구 호출 수

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RunResult":
        names = {f.name for f in fields(cls)}
        required = {
            f.name for f in fields(cls) if f.default is MISSING and f.default_factory is MISSING
        }
        missing = required - data.keys()
        if missing:
            raise ValueError(f"missing fields: {sorted(missing)}")
        return cls(**{k: v for k, v in data.items() if k in names})


@dataclass
class RunMeta:
    """재현에 필요한 정보. `sob run` 한 번에 하나."""

    run_id: str
    sob_version: str
    started_at: str
    finished_at: str | None
    config_path: str | None
    config: dict[str, Any]
    seed: int
    tool: str
    tool_version: str
    agent: str
    agent_version: str
    model: str
    suite: str
    python_version: str
    platform: str
    argv: list[str] = field(default_factory=list)
    stopped_reason: str | None = None
    meter: dict[str, Any] | None = None  # meter를 썼다면 업스트림, 가격표 기준일, 고정 조건
    agent_info: dict[str, Any] | None = None  # 에이전트 버전·바이너리 해시·설정
    tool_info: dict[str, Any] | None = None  # 도구 버전·추가 허용 명령


def append_results(path: Path, results: Iterable[RunResult]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        for r in results:
            f.write(r.to_json() + "\n")


def load_results(path: Path) -> list[RunResult]:
    """파일 하나 또는 디렉터리 안의 모든 *.jsonl을 읽는다."""
    files = sorted(path.glob("*.jsonl")) if path.is_dir() else [path]
    out: list[RunResult] = []
    for p in files:
        with p.open(encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    out.append(RunResult.from_dict(json.loads(line)))
    return out


def write_meta(path: Path, meta: RunMeta) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        mask_secrets(json.dumps(asdict(meta), ensure_ascii=False, indent=2)) + "\n",
        encoding="utf-8",
        newline="\n",
    )


# --- 비밀값 마스킹 -----------------------------------------------------------

SECRET_ENV_VARS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY")
_SECRET_PATTERNS = [
    re.compile(r"sk-ant-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"sk-[A-Za-z0-9]{20,}"),
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{8,}"),
]
MASK = "***MASKED***"


def mask_secrets(text: str, env: dict[str, str] | None = None) -> str:
    """raw 로그에 키·토큰이 남지 않도록 가린다."""
    env = os.environ if env is None else env
    for name in SECRET_ENV_VARS:
        value = env.get(name)
        if value and len(value) >= 4:
            text = text.replace(value, MASK)
    for pat in _SECRET_PATTERNS:
        if pat.groups:
            text = pat.sub(lambda m: m.group(1) + MASK, text)
        else:
            text = pat.sub(MASK, text)
    return text


def write_raw_log(path: Path, text: str, env: dict[str, str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(mask_secrets(text, env), encoding="utf-8", newline="\n")
