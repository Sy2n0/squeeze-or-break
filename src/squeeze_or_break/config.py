"""Run configuration loading (YAML + CLI overrides)."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

import yaml

DEFAULT_BUDGET_USD = 5.0


@dataclass
class RunConfig:
    tool: str = "baseline"
    agent: str = "fake"
    model: str = "fake-model"
    suite: str = "toy"
    repeats: int = 1
    seed: int = 0
    budget_usd: float = DEFAULT_BUDGET_USD
    output_dir: str = "results"
    tasks: list[str] | None = None  # None means the whole suite
    agent_options: dict[str, Any] = field(default_factory=dict)
    tool_options: dict[str, Any] = field(default_factory=dict)
    # meter (on only for agents that use the API)
    upstream_url: str = "https://api.anthropic.com"
    pricing_file: str = "configs/pricing/anthropic.yaml"
    save_bodies: bool = True  # save masked, gzipped request/response bodies in results/_bodies/ (local only)

    def validate(self) -> None:
        if self.repeats < 1:
            raise ValueError("repeats must be >= 1")
        if self.budget_usd < 0:
            raise ValueError("budget_usd must be >= 0")

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def load_config(path: Path | None = None, overrides: dict[str, Any] | None = None) -> RunConfig:
    data: dict[str, Any] = {}
    if path is not None:
        loaded = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        if not isinstance(loaded, dict):
            raise ValueError(f"config must be a mapping: {path}")
        data.update(loaded)
    for k, v in (overrides or {}).items():
        if v is not None:
            data[k] = v
    known = {f.name for f in fields(RunConfig)}
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"unknown config keys: {sorted(unknown)}")
    cfg = RunConfig(**data)
    cfg.validate()
    return cfg
