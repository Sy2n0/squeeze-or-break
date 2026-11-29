"""에이전트 실행기 공통 인터페이스."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..suites.loader import Task


@dataclass
class AgentRun:
    """에이전트 실행 한 건의 결과. 통과 여부는 runner가 check로 따로 판정한다.

    M2부터 토큰 수는 meter 프록시가 기록한 값으로 대체된다. 가짜 에이전트만 자체 값을 쓴다.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: float = 0.0
    log: str = ""
    error: str | None = None


class Agent(ABC):
    name: str = ""
    # True면 러너가 meter를 띄우고 env의 ANTHROPIC_BASE_URL을 meter 주소로 준다.
    # 그때 토큰·비용은 에이전트 자체 보고가 아니라 meter 기록으로 채운다.
    uses_api: bool = False

    def __init__(self, options: dict[str, Any] | None = None) -> None:
        self.options = dict(options or {})

    @abstractmethod
    def version(self) -> str: ...

    def estimate_cost_usd(self, task: "Task", model: str) -> float:
        """실행 한 건의 예상 비용. 예산 계산과 dry-run에 쓴다."""
        return 0.0

    @abstractmethod
    def run(
        self, task: "Task", workdir: Path, env: dict[str, str], model: str, seed: int
    ) -> AgentRun: ...
