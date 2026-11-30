"""Common interface of compression tool adapters.

There are two ways to attach:
- proxy: `agent -> compression proxy -> meter -> API`
- hook / command wrapper: `agent (+hook) -> meter -> API`

Either way, the adapter returns the environment the agent uses (proxy address, hook settings, etc.) from `setup()`
and cleans up in `teardown()`.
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
        """Install the tool or check that it is installed. Called once at the start of a run."""

    @abstractmethod
    def version(self) -> str:
        """Tool version recorded in the results."""

    @abstractmethod
    def setup(self, workdir: Path, env: dict[str, str]) -> dict[str, str]:
        """Called right before each task run. Returns the env to pass to the agent."""

    def extra_allowed_tools(self) -> list[str]:
        """Agent commands allowed only for this tool's runs (e.g. the wrapper command `Bash(rtk *)`).

        The common allowlist (configs/agents/*.yaml) is the same for every tool. Only the tool's own commands go here.
        """
        return []

    @abstractmethod
    def teardown(self) -> None:
        """Called right after each task run (also when it failed)."""
