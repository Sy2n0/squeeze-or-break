"""Loading the per-model price table (YAML) and computing the cost of one request."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .usage import Usage

PRICE_FIELDS = ("input", "cache_write_5m", "cache_write_1h", "cache_read", "output")

# The only conditions the benchmark prices. Anything else gets cost=null + a flag.
STANDARD_SPEED = "standard"
DEFAULT_INFERENCE_GEO = "global"


@dataclass(frozen=True)
class Price:
    input: float
    cache_write_5m: float
    cache_write_1h: float
    cache_read: float
    output: float

    @classmethod
    def from_dict(cls, d: dict[str, Any], where: str) -> "Price":
        missing = [f for f in PRICE_FIELDS if f not in d]
        if missing:
            raise ValueError(f"{where}: missing price fields {missing}")
        return cls(**{f: float(d[f]) for f in PRICE_FIELDS})


@dataclass(frozen=True)
class ModelPricing:
    model: str
    base: Price
    tiers: tuple[tuple[int, Price], ...] = ()  # (above_prompt_tokens, price), ascending

    def price_for(self, prompt_tokens: int) -> Price:
        chosen = self.base
        for threshold, price in self.tiers:
            if prompt_tokens > threshold:
                chosen = price
        return chosen


@dataclass
class PriceTable:
    as_of: str
    source: str
    models: dict[str, ModelPricing]
    aliases: dict[str, str] = field(default_factory=dict)

    def lookup(self, model: str | None) -> ModelPricing | None:
        if not model:
            return None
        key = self.aliases.get(model, model)
        return self.models.get(key)


def load_price_table(path: Path) -> PriceTable:
    data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    for k in ("as_of", "source", "models"):
        if k not in data:
            raise ValueError(f"{path}: missing {k!r}")
    if data.get("unit", "per_mtok") != "per_mtok":
        raise ValueError(f"{path}: only unit=per_mtok is supported")
    models: dict[str, ModelPricing] = {}
    aliases: dict[str, str] = {}
    for model_id, spec in data["models"].items():
        where = f"{path}:{model_id}"
        tiers = tuple(
            sorted(
                (int(t["above_prompt_tokens"]), Price.from_dict(t, f"{where}.tiers"))
                for t in spec.get("tiers", [])
            )
        )
        models[model_id] = ModelPricing(model_id, Price.from_dict(spec, where), tiers)
        for a in spec.get("aliases", []):
            if a in aliases or a in data["models"]:
                raise ValueError(f"{where}: duplicate alias {a!r}")
            aliases[a] = model_id
    return PriceTable(str(data["as_of"]), str(data["source"]), models, aliases)


@dataclass
class CostResult:
    cost_usd: float | None
    flags: list[str]


def compute_cost(
    usage: Usage,
    model: str | None,
    table: PriceTable,
    *,
    request_speed: str | None = None,
    request_inference_geo: str | None = None,
) -> CostResult:
    flags: list[str] = []

    # No price unless standard mode and the default geo.
    speeds = {s for s in (request_speed, usage.speed) if s is not None}
    if speeds - {STANDARD_SPEED}:
        flags.append(f"nonstandard_speed:{','.join(sorted(speeds - {STANDARD_SPEED}))}")
    if request_inference_geo is not None and request_inference_geo != DEFAULT_INFERENCE_GEO:
        flags.append(f"nonstandard_inference_geo:{request_inference_geo}")

    mp = table.lookup(model)
    if mp is None:
        flags.append(f"unpriced_model:{model}")

    # If the TTL breakdown does not add up to the total, the rest is priced at the 5-minute rate and flagged.
    w5 = usage.cache_write_5m_tokens
    w1 = usage.cache_write_1h_tokens
    if w5 is None and w1 is None:
        w5, w1 = usage.cache_write_tokens, 0
        if usage.cache_write_tokens:
            flags.append("cache_breakdown_missing")
    else:
        w5, w1 = w5 or 0, w1 or 0
        if w5 + w1 != usage.cache_write_tokens:
            flags.append("cache_breakdown_mismatch")
            w5 = max(0, usage.cache_write_tokens - w1)

    if mp is None or any(f.startswith("nonstandard_") for f in flags):
        return CostResult(None, flags)

    p = mp.price_for(usage.prompt_tokens)
    cost = (
        usage.input_tokens * p.input
        + w5 * p.cache_write_5m
        + w1 * p.cache_write_1h
        + usage.cache_read_tokens * p.cache_read
        + usage.output_tokens * p.output
    ) / 1_000_000
    return CostResult(round(cost, 10), flags)
