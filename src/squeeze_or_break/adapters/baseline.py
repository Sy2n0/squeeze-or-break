"""No compression. The baseline for every tool."""

from __future__ import annotations

from pathlib import Path

from .. import __version__
from .base import Adapter


class BaselineAdapter(Adapter):
    name = "baseline"

    def install(self) -> None:
        return None

    def version(self) -> str:
        return f"builtin-{__version__}"

    def setup(self, workdir: Path, env: dict[str, str]) -> dict[str, str]:
        return dict(env)

    def teardown(self) -> None:
        return None
