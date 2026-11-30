"""Fake upstream and raw socket client for tests.

Both work at the byte level, so the tests can see that the meter does not change a single byte of requests or responses.
- FakeUpstream: records requests as received and writes response bytes according to a script (ScriptedResponse).
  Each chunk is sent separately, and a gate (threading.Event) can pause it in the middle.
- raw_request: sends exactly the given bytes and reads the response with http.client.
"""

from __future__ import annotations

import asyncio
import gzip
import http.client
import json
import socket
import threading
from dataclasses import dataclass, field
from typing import Callable


@dataclass
class RecordedRequest:
    method: str
    target: str
    headers: list[tuple[str, str]]
    body: bytes

    def header(self, name: str) -> str | None:
        for k, v in self.headers:
            if k.lower() == name.lower():
                return v
        return None


@dataclass
class ScriptedResponse:
    status: int = 200
    reason: str = "OK"
    headers: list[tuple[str, str]] = field(default_factory=list)
    chunks: list[bytes] = field(default_factory=list)
    chunked: bool = True  # False sends with Content-Length
    gate_after: int | None = None  # after sending the chunk at this index, wait until the gate opens
    gate: threading.Event | None = None

    @property
    def body(self) -> bytes:
        return b"".join(self.chunks)


Handler = Callable[[RecordedRequest], ScriptedResponse]


class FakeUpstream:
    def __init__(self, handler: Handler) -> None:
        self.handler = handler
        self.received: list[RecordedRequest] = []
        self.port = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: asyncio.base_events.Server | None = None
        self._ready = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def __enter__(self) -> "FakeUpstream":
        self._thread.start()
        self._ready.wait(10)
        return self

    def __exit__(self, *exc: object) -> None:
        assert self._loop is not None and self._server is not None

        async def shutdown() -> None:
            self._server.close()
            await self._server.wait_closed()

        asyncio.run_coroutine_threadsafe(shutdown(), self._loop).result(10)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(10)

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        self._loop = loop
        asyncio.set_event_loop(loop)
        self._server = loop.run_until_complete(
            asyncio.start_server(self._conn, "127.0.0.1", 0)
        )
        self.port = self._server.sockets[0].getsockname()[1]
        self._ready.set()
        loop.run_forever()
        pending = [t for t in asyncio.all_tasks(loop) if not t.done()]
        for t in pending:
            t.cancel()
        loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        loop.close()

    async def _conn(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                head = await reader.readuntil(b"\r\n\r\n")
                lines = head.decode("latin-1").split("\r\n")
                method, target, _ = lines[0].split(" ", 2)
                headers = []
                for ln in lines[1:]:
                    if ln:
                        k, _, v = ln.partition(":")
                        headers.append((k, v.strip()))
                req = RecordedRequest(method, target, headers, b"")
                length = req.header("content-length")
                if length:
                    req.body = await reader.readexactly(int(length))
                self.received.append(req)
                await self._respond(writer, self.handler(req))
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()

    async def _respond(self, writer: asyncio.StreamWriter, r: ScriptedResponse) -> None:
        head = f"HTTP/1.1 {r.status} {r.reason}\r\n"
        for k, v in r.headers:
            head += f"{k}: {v}\r\n"
        if r.chunked:
            head += "Transfer-Encoding: chunked\r\n"
        else:
            head += f"Content-Length: {len(r.body)}\r\n"
        writer.write((head + "\r\n").encode("latin-1"))
        await writer.drain()
        for i, c in enumerate(r.chunks):
            writer.write(b"%x\r\n%s\r\n" % (len(c), c) if r.chunked else c)
            await writer.drain()
            if r.gate is not None and r.gate_after == i:
                await asyncio.get_running_loop().run_in_executor(None, r.gate.wait, 10)
        if r.chunked:
            writer.write(b"0\r\n\r\n")
            await writer.drain()


def raw_request(
    port: int,
    method: str,
    target: str,
    headers: list[tuple[str, str]],
    body: bytes = b"",
    timeout: float = 10.0,
) -> tuple[socket.socket, http.client.HTTPResponse]:
    """Send the request bytes exactly as given. The response is read only up to begin() and returned."""
    sock = socket.create_connection(("127.0.0.1", port), timeout=timeout)
    head = f"{method} {target} HTTP/1.1\r\n"
    for k, v in headers:
        head += f"{k}: {v}\r\n"
    if body:
        head += f"Content-Length: {len(body)}\r\n"
    sock.sendall((head + "\r\n").encode("latin-1") + body)
    resp = http.client.HTTPResponse(sock, method=method)
    resp.begin()
    return sock, resp


# --- scripted Messages API responses ------------------------------------------------

UPSTREAM_HEADERS = [
    ("Date", "Sun, 29 Nov 2026 00:00:00 GMT"),
    ("Server", "fake-upstream"),
    ("request-id", "req_fake_123"),
    ("anthropic-ratelimit-requests-remaining", "99"),
    ("X-Custom-Dup", "a"),
    ("X-Custom-Dup", "b"),
]


def sse(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()


def streaming_events(
    *,
    model: str = "claude-opus-5-5",
    start_usage: dict | None = None,
    deltas: list[dict] | None = None,
    text: str = "Hello, wörld ☃ 🌍",
    stop: bool = True,
    extra: list[bytes] | None = None,
) -> bytes:
    start_usage = start_usage or {
        "input_tokens": 25,
        "cache_creation_input_tokens": 1000,
        "cache_read_input_tokens": 5000,
        "cache_creation": {"ephemeral_5m_input_tokens": 1000, "ephemeral_1h_input_tokens": 0},
        "output_tokens": 1,
        "service_tier": "standard",
    }
    deltas = deltas if deltas is not None else [{"output_tokens": 15}]
    out = sse(
        "message_start",
        {
            "type": "message_start",
            "message": {
                "id": "msg_fake",
                "type": "message",
                "role": "assistant",
                "content": [],
                "model": model,
                "stop_reason": None,
                "stop_sequence": None,
                "usage": start_usage,
            },
        },
    )
    out += sse("content_block_start", {"type": "content_block_start", "index": 0,
                                       "content_block": {"type": "text", "text": ""}})
    out += sse("ping", {"type": "ping"})
    for piece in (text[: len(text) // 2], text[len(text) // 2:]):
        out += sse("content_block_delta", {"type": "content_block_delta", "index": 0,
                                           "delta": {"type": "text_delta", "text": piece}})
    out += sse("content_block_stop", {"type": "content_block_stop", "index": 0})
    for e in extra or []:
        out += e
    for i, d in enumerate(deltas):
        out += sse("message_delta", {"type": "message_delta",
                                     "delta": {"stop_reason": "end_turn" if i == len(deltas) - 1 else None,
                                               "stop_sequence": None},
                                     "usage": d})
    if stop:
        out += sse("message_stop", {"type": "message_stop"})
    return out


def json_message(model: str = "claude-opus-5-5", usage: dict | None = None) -> bytes:
    usage = usage or {
        "input_tokens": 100,
        "output_tokens": 50,
        "cache_creation_input_tokens": 2000,
        "cache_read_input_tokens": 0,
        "cache_creation": {"ephemeral_5m_input_tokens": 0, "ephemeral_1h_input_tokens": 2000},
        "service_tier": "standard",
    }
    return json.dumps(
        {"id": "msg_json", "type": "message", "role": "assistant", "model": model,
         "content": [{"type": "text", "text": "hi"}], "stop_reason": "end_turn",
         "stop_sequence": None, "usage": usage}
    ).encode()


def split_awkwardly(data: bytes) -> list[bytes]:
    """Cut at awkward places: in the middle of events, in the middle of UTF-8 multibyte characters, etc."""
    cuts = [1, 2, 7, 13, 31, 64, 65, 100, 101, 257]
    # also cut right after the first byte of a multibyte character
    idx = data.find("☃".encode())
    if idx >= 0:
        cuts.append(idx + 1)
    cuts = sorted({c for c in cuts if 0 < c < len(data)})
    out, prev = [], 0
    for c in cuts:
        out.append(data[prev:c])
        prev = c
    out.append(data[prev:])
    return [c for c in out if c]


def gzip_bytes(data: bytes) -> bytes:
    return gzip.compress(data, mtime=0)
