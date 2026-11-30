"""Incremental SSE parser.

Produces the same events wherever chunk boundaries fall (mid-event, mid UTF-8 character, between CR and LF).
Line endings follow the SSE spec: CRLF, LF and CR are all accepted.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SSEEvent:
    event: str  # the `event:` field; "message" if absent
    data: str  # the `data:` lines joined with "\n"


class SSEParser:
    def __init__(self) -> None:
        self._buf = bytearray()
        self._pending_cr = False  # if the previous chunk ended with CR, the next LF ends the same line
        self._event: str | None = None
        self._data: list[str] = []

    def feed(self, chunk: bytes) -> list[SSEEvent]:
        out: list[SSEEvent] = []
        i = 0
        if self._pending_cr and chunk[:1] == b"\n":
            i = 1
        self._pending_cr = False
        n = len(chunk)
        while i < n:
            b = chunk[i]
            if b == 0x0D:  # CR
                self._line_done(out)
                if i + 1 < n:
                    if chunk[i + 1] == 0x0A:
                        i += 1
                else:
                    self._pending_cr = True
            elif b == 0x0A:  # LF
                self._line_done(out)
            else:
                self._buf.append(b)
            i += 1
        return out

    def _line_done(self, out: list[SSEEvent]) -> None:
        line = self._buf.decode("utf-8", errors="replace")
        self._buf.clear()
        if line == "":
            if self._data or self._event is not None:
                out.append(SSEEvent(self._event or "message", "\n".join(self._data)))
            self._event = None
            self._data = []
            return
        if line.startswith(":"):
            return  # comment
        name, sep, value = line.partition(":")
        if sep and value.startswith(" "):
            value = value[1:]
        if name == "event":
            self._event = value
        elif name == "data":
            self._data.append(value)
        # other fields such as id and retry are unrelated to usage and ignored
