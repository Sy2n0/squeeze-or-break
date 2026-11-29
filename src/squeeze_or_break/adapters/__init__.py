from __future__ import annotations

from typing import Any

from .base import Adapter
from .baseline import BaselineAdapter

ADAPTERS: dict[str, type[Adapter]] = {
    BaselineAdapter.name: BaselineAdapter,
}


def get_adapter(name: str, options: dict[str, Any] | None = None) -> Adapter:
    try:
        cls = ADAPTERS[name]
    except KeyError:
        raise ValueError(f"unknown tool: {name!r} (available: {sorted(ADAPTERS)})") from None
    return cls(options)


__all__ = ["ADAPTERS", "Adapter", "BaselineAdapter", "get_adapter"]
