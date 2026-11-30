"""Meter record schema (one request = one JSONL line) and per-task aggregation."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable

TAG_PREFIX = "_sob"


@dataclass(frozen=True)
class Tag:
    """Which run / task / repeat a request belongs to."""

    run_id: str
    task_id: str
    repeat: int

    @property
    def path_prefix(self) -> str:
        return f"/{TAG_PREFIX}/{self.run_id}/{self.task_id}/{self.repeat}"

    @classmethod
    def split_path(cls, raw_path: str) -> tuple["Tag | None", str]:
        """`/_sob/<run>/<task>/<repeat>/rest?q` -> (Tag, `/rest?q`). Without a tag: (None, the original path)."""
        path, sep, query = raw_path.partition("?")
        parts = path.split("/", 5)  # ["", "_sob", run, task, repeat, rest]
        if len(parts) >= 5 and parts[0] == "" and parts[1] == TAG_PREFIX and parts[4].isdigit():
            rest = "/" + (parts[5] if len(parts) == 6 else "")
            return cls(parts[2], parts[3], int(parts[4])), rest + sep + query
        return None, raw_path


@dataclass
class MeterRecord:
    seq: int
    timestamp: str
    run_id: str | None
    task_id: str | None
    repeat: int | None
    method: str
    path: str  # path sent upstream (after removing the tag)
    status: int | None
    metered: bool  # whether it is POST /v1/messages (counted for tokens and cost)
    stream: bool
    model: str | None = None
    message_id: str | None = None
    upstream_request_id: str | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cache_write_5m_tokens: int | None = None
    cache_write_1h_tokens: int | None = None
    service_tier: str | None = None
    speed: str | None = None
    inference_geo: str | None = None
    request_model: str | None = None  # model in the request body (model is taken from the response)
    request_speed: str | None = None
    request_inference_geo: str | None = None
    usage_complete: bool = False
    client_disconnected: bool = False
    error: str | None = None
    flags: list[str] = field(default_factory=list)
    cost_usd: float | None = None
    pricing_as_of: str | None = None
    latency_s: float | None = None
    ttfb_s: float | None = None
    request_bytes: int = 0
    response_bytes: int = 0
    request_headers: dict[str, str] = field(default_factory=dict)  # allowlisted only
    response_headers: dict[str, str] = field(default_factory=dict)  # allowlisted only
    raw_usage: dict[str, Any] = field(default_factory=dict)
    body_files: dict[str, str] | None = None  # body locations for local debugging (outside public results)

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False)

    @property
    def tag(self) -> Tag | None:
        if self.run_id is None or self.task_id is None or self.repeat is None:
            return None
        return Tag(self.run_id, self.task_id, self.repeat)


def append_record(path: Path, rec: MeterRecord) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as f:
        f.write(rec.to_json() + "\n")


def load_records(path: Path) -> list[MeterRecord]:
    out = []
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                out.append(MeterRecord(**json.loads(line)))
    return out


@dataclass
class MeterTotals:
    api_requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float | None = 0.0
    warnings: list[str] = field(default_factory=list)


def aggregate(records: Iterable[MeterRecord]) -> MeterTotals:
    """Combine the records of one task run. cost=None if any request could not be priced."""
    t = MeterTotals()
    warnings: set[str] = set()
    for r in records:
        if not r.metered:
            continue
        t.api_requests += 1
        t.input_tokens += r.input_tokens
        t.output_tokens += r.output_tokens
        t.cache_read_tokens += r.cache_read_tokens
        t.cache_write_tokens += r.cache_write_tokens
        warnings.update(r.flags)
        if r.error:
            warnings.add(r.error)
        is_ok = r.status is not None and 200 <= r.status < 300
        if not is_ok:
            warnings.add(f"http_status:{r.status}")
        elif not r.usage_complete:
            warnings.add("usage_incomplete")
        if r.client_disconnected:
            warnings.add("client_disconnected")
        if is_ok and r.cost_usd is None:
            t.cost_usd = None
        elif t.cost_usd is not None and r.cost_usd is not None:
            t.cost_usd += r.cost_usd
    if t.cost_usd is not None:
        t.cost_usd = round(t.cost_usd, 10)
    t.warnings = sorted(warnings)
    return t
