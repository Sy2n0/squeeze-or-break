"""Common interface of agent runners."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..suites.loader import Task


@dataclass
class AgentRun:
    """Result of one agent run. Pass/fail is judged separately by the runner's check.

    From M2 on, token counts come from the meter proxy. Only the fake agent uses its own values.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cost_usd: float = 0.0
    log: str = ""
    error: str | None = None
    # run info reported by the agent (not tokens or cost, so independent of the meter)
    num_turns: int | None = None
    terminal_reason: str | None = None  # e.g. Claude Code's terminal_reason (max_turns, etc.), sob_timeout
    permission_denials: int = 0
    self_reported_cost_usd: float | None = None  # for reference only; results use the meter's cost
    fast_mode_state: str | None = None
    warnings: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)  # the agent's raw result (saved under results/<run>/agent/)


class Agent(ABC):
    name: str = ""
    # If True, the runner starts the meter and sets ANTHROPIC_BASE_URL in env to the meter's address.
    # Tokens and cost then come from the meter's records, not from the agent's own report.
    uses_api: bool = False

    def __init__(self, options: dict[str, Any] | None = None) -> None:
        self.options = dict(options or {})

    @abstractmethod
    def version(self) -> str: ...

    def estimate_cost_usd(self, task: "Task", model: str, price_table: Any = None) -> float:
        """Expected cost of one run. Used for budgeting and dry runs."""
        return 0.0

    def describe(self) -> dict[str, Any]:
        """Reproducibility info for meta (version, settings, etc.)."""
        return {"version": self.version(), "options": self.options}

    @abstractmethod
    def run(
        self,
        task: "Task",
        workdir: Path,
        env: dict[str, str],
        model: str,
        seed: int,
        *,
        extra_allowed_tools: list[str] = (),  # tool wrapper commands (set by the adapter)
        max_budget_usd: float | None = None,  # remaining budget; also passed to the agent's own limit
    ) -> AgentRun: ...
