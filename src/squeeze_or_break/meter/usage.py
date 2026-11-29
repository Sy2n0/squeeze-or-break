"""Messages API 응답에서 usage를 뽑는다.

스트리밍 규칙 (https://platform.claude.com/docs/en/build-with-claude/streaming):
- `message_start.message.usage`가 시작값이다. TTL별 캐시 쓰기 분해(`cache_creation`)는 여기에만 있다.
- `message_delta`는 한 번 이상 오고, 그 usage 값은 **누적값**이다.
  그래서 더하지 않고, null이 아닌 필드를 최신 값으로 덮어쓴다.
- `ping`과 모르는 이벤트 타입은 무시한다. `error` 이벤트는 오류로 기록한다.
- `message_stop`을 받아야 usage가 완결된 것으로 본다.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from .sse import SSEEvent, SSEParser


@dataclass
class Usage:
    """요청 한 건의 정규화된 usage. input_tokens는 API 정의대로 캐시되지 않은 입력만이다."""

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
        """전체 입력 = input + cache_write + cache_read (Messages API 문서 정의)."""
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
    """누적값 규칙: delta의 null이 아닌 필드로 덮어쓴다. 없는 필드는 base 값을 유지한다."""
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
    complete: bool = False  # message_stop 수신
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
        # ping, content_block_* 및 모르는 이벤트는 usage와 무관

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
