"""대본대로 도구를 호출하는 가짜 모델 (Messages API 형식). 실제 Claude Code 바이너리를 비용 없이 시험한다."""

from __future__ import annotations

import itertools
import json
import threading
from dataclasses import dataclass, field

from fakes import RecordedRequest, ScriptedResponse, sse

MODEL = "claude-haiku-5-5"
_ids = itertools.count(1)


def _usage(inp=1000, out=20):
    return {"input_tokens": inp, "output_tokens": out, "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
            "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 0},
            "service_tier": "standard"}


def tool_use_stream(name: str, tool_input: dict) -> bytes:
    tid = f"toolu_fake_{next(_ids):04d}"
    out = sse("message_start", {"type": "message_start", "message": {
        "id": f"msg_fake_{tid}", "type": "message", "role": "assistant", "content": [],
        "model": MODEL, "stop_reason": None, "stop_sequence": None, "usage": _usage(out=1)}})
    out += sse("content_block_start", {"type": "content_block_start", "index": 0,
                                       "content_block": {"type": "tool_use", "id": tid, "name": name,
                                                         "input": {}}})
    out += sse("content_block_delta", {"type": "content_block_delta", "index": 0,
                                       "delta": {"type": "input_json_delta",
                                                 "partial_json": json.dumps(tool_input)}})
    out += sse("content_block_stop", {"type": "content_block_stop", "index": 0})
    out += sse("message_delta", {"type": "message_delta",
                                 "delta": {"stop_reason": "tool_use", "stop_sequence": None},
                                 "usage": {"output_tokens": 20}})
    out += sse("message_stop", {"type": "message_stop"})
    return out


def text_stream(text: str) -> bytes:
    out = sse("message_start", {"type": "message_start", "message": {
        "id": f"msg_fake_text_{next(_ids)}", "type": "message", "role": "assistant", "content": [],
        "model": MODEL, "stop_reason": None, "stop_sequence": None, "usage": _usage(out=1)}})
    out += sse("content_block_start", {"type": "content_block_start", "index": 0,
                                       "content_block": {"type": "text", "text": ""}})
    out += sse("content_block_delta", {"type": "content_block_delta", "index": 0,
                                       "delta": {"type": "text_delta", "text": text}})
    out += sse("content_block_stop", {"type": "content_block_stop", "index": 0})
    out += sse("message_delta", {"type": "message_delta",
                                 "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                                 "usage": {"output_tokens": 5}})
    out += sse("message_stop", {"type": "message_stop"})
    return out


def text_json(text: str) -> bytes:
    return json.dumps({"id": "msg_fake_json", "type": "message", "role": "assistant", "model": MODEL,
                       "content": [{"type": "text", "text": text}], "stop_reason": "end_turn",
                       "stop_sequence": None, "usage": _usage(out=5)}).encode()


@dataclass
class FakeModel:
    """steps[i]가 i번째 에이전트 턴의 응답. ("Bash", {"command": ...}) 또는 ("text", "...")."""

    steps: list[tuple[str, object]]
    loop_last: bool = False  # True면 대본이 끝나도 마지막 단계를 계속 반복 (턴 제한 시험)
    stall: threading.Event | None = None  # 지정하면 응답 첫 청크 뒤 이 이벤트까지 멈춤 (시간 제한 시험)
    agent_requests: list[dict] = field(default_factory=list)
    side_requests: list[dict] = field(default_factory=list)

    def __call__(self, req: RecordedRequest) -> ScriptedResponse:
        hdrs = [("Content-Type", "text/event-stream"), ("request-id", "req_fake_model")]
        try:
            body = json.loads(req.body) if req.body else {}
        except ValueError:
            body = {}
        path = req.target.split("?", 1)[0]
        if req.method != "POST" or path != "/v1/messages":
            return ScriptedResponse(headers=[("Content-Type", "application/json")],
                                    chunks=[b'{"input_tokens": 10}'], chunked=False)
        stream = bool(body.get("stream"))
        if not body.get("tools"):
            # 제목 생성 등 도구 없는 부수 요청
            self.side_requests.append(body)
            if stream:
                return ScriptedResponse(headers=hdrs, chunks=[text_stream("ok")])
            return ScriptedResponse(headers=[("Content-Type", "application/json")],
                                    chunks=[text_json("ok")], chunked=False)
        turn = sum(1 for m in body.get("messages", []) if m.get("role") == "assistant")
        self.agent_requests.append(body)
        idx = turn if turn < len(self.steps) else (len(self.steps) - 1 if self.loop_last else None)
        if idx is None:
            kind, arg = "text", "done"
        else:
            kind, arg = self.steps[idx]
        payload = text_stream(str(arg)) if kind == "text" else tool_use_stream(kind, arg)
        if self.stall is not None:
            return ScriptedResponse(headers=hdrs, chunks=[payload[:30], payload[30:]],
                                    gate_after=0, gate=self.stall)
        return ScriptedResponse(headers=hdrs, chunks=[payload])


def tool_results(body: dict) -> list[dict]:
    """요청의 마지막 user 메시지에 담긴 tool_result 블록들."""
    for m in reversed(body.get("messages", [])):
        if m.get("role") == "user" and isinstance(m.get("content"), list):
            return [b for b in m["content"] if b.get("type") == "tool_result"]
    return []


def result_text(block: dict) -> str:
    c = block.get("content")
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        return "".join(x.get("text", "") for x in c if isinstance(x, dict))
    return ""
