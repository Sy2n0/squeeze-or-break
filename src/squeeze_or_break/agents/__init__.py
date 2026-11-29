from __future__ import annotations

from typing import Any

from .base import Agent, AgentRun
from .fake import FakeAgent

AGENTS: dict[str, type[Agent]] = {
    FakeAgent.name: FakeAgent,
}


def get_agent(name: str, options: dict[str, Any] | None = None) -> Agent:
    try:
        cls = AGENTS[name]
    except KeyError:
        raise ValueError(f"unknown agent: {name!r} (available: {sorted(AGENTS)})") from None
    return cls(options)


__all__ = ["AGENTS", "Agent", "AgentRun", "FakeAgent", "get_agent"]
