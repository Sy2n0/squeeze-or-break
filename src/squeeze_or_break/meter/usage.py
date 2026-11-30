"""Extract usage from Messages API responses.

Streaming rules (https://platform.claude.com/docs/en/build-with-claude/streaming):
- `message_start.message.usage` is the starting value. The per-TTL cache-write breakdown (`cache_creation`) is only there.
- `message_delta` arrives one or more times, and its usage values are **cumulative**.
  So they are not added up; non-null fields overwrite with the latest value.
- `ping` and unknown event types are ignored. `error` events are recorded as errors.
- usage is complete only after `message_stop` arrives.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from .sse import SSEEvent, SSEParser


@dataclass
class Usage:
    """Normalized usage of one request. input_tokens is uncached input only, as the API defines it."""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0  # cache_creation_input_tokens
    cache_write_5m_tokens: int | None = None  # cache_creation.ephemeral_5m_input_tokens
    cache_write_1h_tokens: int | None = None  # cache_creation.ephemeral_1h_input_tokens
    service_tier: str | None = None
    speed: str | None = None
    inference_geo: str | None = None

    @property
    def prompt_tokens(self) -> int:
        """Total input = input + cache_write + cache_read (as defined in the Messages API docs)."""
        return self.input_tokens + self.cache_write_tokens + self.cache_read_tokens

    @classmethod
    def from_api(cls, raw: dict[str, Any]) -> "Usage":
        cc = raw.get("cache_creation") or None
        return cls(
            input_tokens=int(raw.get("input_tokens") or 0),
            output_tokens=int(raw.get("output_tokens") or 0),
            cache_read_tokens=int(raw.get("cache_read_input_tokens") or 0),
            cache_write_tokens=int(raw.get("cache_creation_input_tokens") or 0),
            cache_write_5m_tokens=(
                int(cc.get("ephemeral_5m_input_tokens") or 0) if isinstance(cc, dict) else None
            ),
            cache_write_1h_tokens=(
                int(cc.get("ephemeral_1h_input_tokens") or 0) if isinstance(cc, dict) else None
            ),
            service_tier=raw.get("service_tier"),
            speed=raw.get("speed"),
            inference_geo=raw.get("inference_geo"),
        )


def merge_delta_usage(base: dict[str, Any], delta: dict[str, Any]) -> dict[str, Any]:
    """Cumulative rule: overwrite with the delta's non-null fields. Missing fields keep the base value."""
    out = dict(base)
    for k, v in delta.items():
        if v is not None:
            out[k] = v
    return out


@dataclass
class StreamUsageAccumulator:
    raw_usage: dict[str, Any] = field(default_factory=dict)
    model: str | None = None
    message_id: str | None = None
    saw_start: bool = False
    complete: bool = False  # message_stop received
    error: str | None = None
    events: int = 0
    _parser: SSEParser = field(default_factory=SSEParser, repr=False)

    def feed(self, chunk: bytes) -> None:
        for ev in self._parser.feed(chunk):
            self.on_event(ev)

    def on_event(self, ev: SSEEvent) -> None:
        self.events += 1
        try:
            data = json.loads(ev.data) if ev.data else {}
        except json.JSONDecodeError:
            self.error = self.error or f"bad_json_in_event:{ev.event}"
            return
        if not isinstance(data, dict):
            return
        typ = data.get("type") or ev.event
        if typ == "message_start":
            msg = data.get("message") or {}
            self.saw_start = True
            self.model = msg.get("model")
            self.message_id = msg.get("id")
            self.raw_usage = dict(msg.get("usage") or {})
        elif typ == "message_delta":
            self.raw_usage = merge_delta_usage(self.raw_usage, data.get("usage") or {})
        elif typ == "message_stop":
            self.complete = True
        elif typ == "error":
            err = data.get("error") or {}
            self.error = f"stream_error:{err.get('type', 'unknown')}"
        # ping, content_block_* and unknown events are unrelated to usage

    def usage(self) -> Usage | None:
        return Usage.from_api(self.raw_usage) if self.saw_start else None


@dataclass
class ParsedResponse:
    usage: Usage | None
    raw_usage: dict[str, Any]
    model: str | None
    message_id: str | None
    complete: bool
    error: str | None


def parse_json_response(body: bytes) -> ParsedResponse:
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return ParsedResponse(None, {}, None, None, False, "bad_json_response")
    if not isinstance(data, dict):
        return ParsedResponse(None, {}, None, None, False, "bad_json_response")
    if data.get("type") == "error":
        err = data.get("error") or {}
        return ParsedResponse(None, {}, None, None, True, f"api_error:{err.get('type', 'unknown')}")
    raw = data.get("usage")
    if not isinstance(raw, dict):
        return ParsedResponse(None, {}, data.get("model"), data.get("id"), False, "no_usage")
    return ParsedResponse(
        Usage.from_api(raw), dict(raw), data.get("model"), data.get("id"), True, None
    )
