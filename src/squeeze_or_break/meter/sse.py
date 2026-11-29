"""증분 SSE 파서.

청크 경계가 어디서 잘리든(이벤트 중간, UTF-8 문자 중간, CR과 LF 사이) 같은 이벤트를 낸다.
줄 끝은 SSE 규격대로 CRLF, LF, CR을 모두 인정한다.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class SSEEvent:
    event: str  # `event:` 필드. 없으면 "message"
    data: str  # `data:` 줄들을 "\n"으로 이은 값


class SSEParser:
    def __init__(self) -> None:
        self._buf = bytearray()
        self._pending_cr = False  # 직전 청크가 CR로 끝났으면 다음 LF는 같은 줄 끝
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
            return  # 주석
        name, sep, value = line.partition(":")
        if sep and value.startswith(" "):
            value = value[1:]
        if name == "event":
            self._event = value
        elif name == "data":
            self._data.append(value)
        # id, retry 등 다른 필드는 usage와 무관하므로 무시
