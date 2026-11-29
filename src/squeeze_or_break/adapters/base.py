"""압축 도구 어댑터 공통 인터페이스.

붙는 방식은 두 가지다.
- 프록시형: `에이전트 → 압축 프록시 → meter → API`
- 훅·명령어 래퍼형: `에이전트(+훅) → meter → API`

어느 쪽이든 어댑터는 `setup()`에서 에이전트가 쓸 환경변수(프록시 주소, 훅 설정 등)를
돌려주고, `teardown()`에서 정리한다.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any


class Adapter(ABC):
    name: str = ""

    def __init__(self, options: dict[str, Any] | None = None) -> None:
        self.options = dict(options or {})

    @abstractmethod
    def install(self) -> None:
        """도구를 설치하거나 설치 여부를 확인한다. 실행 시작 시 한 번 호출."""

    @abstractmethod
    def version(self) -> str:
        """결과에 기록할 도구 버전."""

    @abstractmethod
    def setup(self, workdir: Path, env: dict[str, str]) -> dict[str, str]:
        """태스크 실행 한 건 직전에 호출. 에이전트에 넘길 env를 돌려준다."""

    def extra_allowed_tools(self) -> list[str]:
        """이 도구 실행에서만 추가로 허용할 에이전트 명령 (예: 래퍼 명령 `Bash(rtk *)`).

        공통 허용 목록(configs/agents/*.yaml)은 모든 도구가 같다. 여기에는 도구 자신의 명령만 넣는다.
        """
        return []

    @abstractmethod
    def teardown(self) -> None:
        """태스크 실행 한 건 직후에 호출 (실패해도 호출된다)."""
