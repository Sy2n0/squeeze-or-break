"""측정 프록시. 요청과 응답을 바꾸지 않고 통과시키면서 usage를 기록한다.

통과 규칙
- 요청: 메서드, 경로(+쿼리), end-to-end 헤더(순서·중복 포함), 본문 바이트를 그대로 보낸다.
  예외: 태그 경로 접두사(`/_sob/...`)는 떼고, Host와 hop-by-hop 헤더는 HTTP 규약상 홉마다 새로 만든다.
- 응답: 상태 코드, end-to-end 헤더, 본문 바이트를 그대로, 받는 즉시 흘려보낸다.
  Content-Encoding(gzip 등)도 풀지 않고 그대로 보낸다. 파싱은 사본을 풀어서 한다.

기록 규칙
- `POST /v1/messages`만 토큰·비용을 집계한다. (`/v1/messages/count_tokens`는 과금되지 않으므로 제외)
- 헤더는 허용 목록만 기록한다. x-api-key, authorization 등은 절대 기록하지 않는다.
- 본문 저장을 켜면 마스킹한 사본을 gzip으로 `bodies_dir`에 저장한다 (공개 결과와 분리된 로컬 디버깅용).
"""

from __future__ import annotations

import asyncio
import gzip
import json
import threading
import time
import zlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import aiohttp
import brotli
import zstandard
from aiohttp import hdrs, web
from multidict import CIMultiDict
from yarl import URL

from ..results import mask_secrets
from .pricing import PriceTable, compute_cost
from .records import MeterRecord, Tag, append_record
from .usage import StreamUsageAccumulator, parse_json_response

HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",  # 요청 쪽은 본문이 같으므로 같은 값으로 다시 계산된다
    }
)
LOGGED_REQUEST_HEADERS = ("anthropic-version", "anthropic-beta", "content-type", "user-agent")
LOGGED_RESPONSE_HEADERS = ("content-type", "content-encoding", "request-id")
# aiohttp 클라이언트가 스스로 붙이는 헤더. 원 요청에 없으면 붙이지 못하게 막는다.
CLIENT_AUTO_HEADERS = ("User-Agent", "Accept", "Accept-Encoding", "Content-Type")

METERED_PATH = "/v1/messages"


class _PassthroughResponse(web.StreamResponse):
    """aiohttp가 업스트림에 없던 Content-Type/Date/Server를 기본값으로 붙이지 못하게 한다.

    aiohttp 내부 메서드(_prepare_headers)에 기대므로, 버전이 바뀌어 동작이 달라지면
    tests/test_meter_proxy.py의 헤더 비교 테스트가 잡아낸다.
    """

    _DEFAULTED = (hdrs.CONTENT_TYPE, hdrs.DATE, hdrs.SERVER)

    def __init__(self, *, upstream_header_names: set[str], **kw: Any) -> None:
        super().__init__(**kw)
        self._upstream_names = upstream_header_names

    async def _prepare_headers(self) -> None:
        await super()._prepare_headers()
        for name in self._DEFAULTED:
            if name.lower() not in self._upstream_names and name in self.headers:
                del self.headers[name]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _hop_by_hop(headers: list[tuple[str, str]]) -> set[str]:
    names = set(HOP_BY_HOP)
    for k, v in headers:
        if k.lower() == "connection":
            names.update(t.strip().lower() for t in v.split(",") if t.strip())
    return names


def _decode_raw_headers(raw: tuple[tuple[bytes, bytes], ...]) -> list[tuple[str, str]]:
    return [(k.decode("latin-1"), v.decode("latin-1")) for k, v in raw]


def _pick(headers: list[tuple[str, str]], allow: tuple[str, ...]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in headers:
        lk = k.lower()
        if lk in allow:
            out[lk] = v if lk not in out else out[lk] + ", " + v
    return out


def _single_decoder(enc: str):
    """한 가지 Content-Encoding을 푸는 증분 함수. 모르는 형식이면 None."""
    if enc in ("gzip", "x-gzip"):
        return zlib.decompressobj(16 + zlib.MAX_WBITS).decompress
    if enc == "deflate":
        return zlib.decompressobj().decompress
    if enc == "br":
        # Claude Code는 Accept-Encoding: gzip, deflate, br, zstd 를 보낸다 (실측)
        return brotli.Decompressor().process
    if enc == "zstd":
        return zstandard.ZstdDecompressor().decompressobj().decompress
    return None


class _Decoder:
    """Content-Encoding을 푸는 증분 디코더 (파싱용 사본에만 쓴다. 전달하는 바이트는 건드리지 않는다)."""

    _ERRORS = (zlib.error, brotli.error, zstandard.ZstdError)

    def __init__(self, encoding: str | None) -> None:
        self.error: str | None = None
        # "gzip, br"처럼 여러 번 적용된 경우 적용 역순으로 푼다 (RFC 9110 8.4)
        encs = [e.strip().lower() for e in (encoding or "").split(",") if e.strip()]
        encs = [e for e in encs if e != "identity"]
        self._steps = []
        for enc in reversed(encs):
            step = _single_decoder(enc)
            if step is None:
                self.error = f"unsupported_content_encoding:{enc}"
                self._steps = []
                break
            self._steps.append(step)

    def feed(self, chunk: bytes) -> bytes:
        if self.error:
            return b""
        try:
            for step in self._steps:
                chunk = step(chunk)
        except self._ERRORS:
            self.error = "bad_compressed_body"
            return b""
        return chunk


def _mask_bytes(data: bytes) -> bytes:
    text = data.decode("utf-8", errors="surrogateescape")
    return mask_secrets(text).encode("utf-8", errors="surrogateescape")


class Meter:
    def __init__(
        self,
        *,
        upstream: str,
        price_table: PriceTable,
        results_dir: Path,
        bodies_dir: Path | None = None,
        expected_model: str | None = None,
    ) -> None:
        self.expected_model = expected_model  # 다르면 요청에 model_mismatch 플래그
        self.upstream = URL(upstream.rstrip("/"))
        self.price_table = price_table
        self.results_dir = Path(results_dir)
        self.bodies_dir = Path(bodies_dir) if bodies_dir else None
        self.current_tag: Tag | None = None  # 경로 태그가 없을 때 쓰는 태그 (러너가 지정)
        self.records: list[MeterRecord] = []
        self._seq = 0
        self._lock = threading.Lock()
        self._idle = threading.Condition(self._lock)
        self._inflight = 0
        self._session: aiohttp.ClientSession | None = None

    # --- 수명 주기 (이벤트 루프 안에서 호출) -------------------------------

    async def start(self) -> None:
        self._session = aiohttp.ClientSession(
            auto_decompress=False,
            timeout=aiohttp.ClientTimeout(total=None, connect=30),
            cookie_jar=aiohttp.DummyCookieJar(),
        )

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()

    def make_app(self) -> web.Application:
        app = web.Application(client_max_size=1024**3)
        app.router.add_route("*", "/{tail:.*}", self.handle)
        return app

    # --- 동기 쪽(러너)에서 쓰는 API --------------------------------------

    def records_for(self, tag: Tag) -> list[MeterRecord]:
        with self._lock:
            return [r for r in self.records if r.tag == tag]

    def wait_idle(self, timeout: float = 10.0) -> bool:
        """처리 중인 요청의 기록이 모두 끝날 때까지 기다린다."""
        with self._idle:
            return self._idle.wait_for(lambda: self._inflight == 0, timeout)

    # --- 요청 처리 -------------------------------------------------------

    def _next_seq(self) -> int:
        with self._lock:
            self._seq += 1
            self._inflight += 1
            return self._seq

    def _finish(self, rec: MeterRecord) -> None:
        run_dir = rec.run_id or "_untagged"
        append_record(self.results_dir / run_dir / "meter.jsonl", rec)
        with self._idle:
            self.records.append(rec)
            self._inflight -= 1
            self._idle.notify_all()

    def _save_body(self, rec: MeterRecord, kind: str, data: bytes) -> str:
        assert self.bodies_dir is not None
        run_dir = rec.run_id or "_untagged"
        name = f"{rec.seq:06d}-{rec.task_id or 'none'}-r{rec.repeat if rec.repeat is not None else 'x'}"
        path = self.bodies_dir / run_dir / f"{name}.{kind}.gz"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(gzip.compress(_mask_bytes(data)))
        return path.as_posix()

    async def handle(self, request: web.Request) -> web.StreamResponse:
        seq = self._next_seq()
        t0 = time.perf_counter()
        raw_path = request.raw_path
        tag, up_path = Tag.split_path(raw_path)
        tag = tag or self.current_tag
        path_only = up_path.split("?", 1)[0]
        metered = request.method == "POST" and path_only.rstrip("/") == METERED_PATH

        body = await request.read()
        in_headers = _decode_raw_headers(request.raw_headers)
        drop = _hop_by_hop(in_headers)
        fwd = CIMultiDict((k, v) for k, v in in_headers if k.lower() not in drop)
        present = {k.lower() for k, _ in in_headers}
        skip_auto = [h for h in CLIENT_AUTO_HEADERS if h.lower() not in present]

        req_json: dict[str, Any] = {}
        if metered:
            try:
                parsed = json.loads(body)
                req_json = parsed if isinstance(parsed, dict) else {}
            except (ValueError, UnicodeDecodeError):
                pass

        rec = MeterRecord(
            seq=seq,
            timestamp=_now(),
            run_id=tag.run_id if tag else None,
            task_id=tag.task_id if tag else None,
            repeat=tag.repeat if tag else None,
            method=request.method,
            path=up_path,
            status=None,
            metered=metered,
            stream=bool(req_json.get("stream")),
            model=req_json.get("model"),
            request_model=req_json.get("model"),
            request_speed=req_json.get("speed"),
            request_inference_geo=req_json.get("inference_geo"),
            request_bytes=len(body),
            request_headers=_pick(in_headers, LOGGED_REQUEST_HEADERS),
            pricing_as_of=self.price_table.as_of if metered else None,
        )
        decoded_resp = bytearray()
        acc: StreamUsageAccumulator | None = None
        try:
            assert self._session is not None
            url = URL(str(self.upstream) + up_path, encoded=True)
            try:
                up = await self._session.request(
                    request.method,
                    url,
                    headers=fwd,
                    data=body if body or request.can_read_body else None,
                    skip_auto_headers=skip_auto,
                    allow_redirects=False,
                    compress=None,
                )
            except (aiohttp.ClientError, OSError) as e:
                rec.error = f"upstream_connect_error:{type(e).__name__}"
                return web.json_response(
                    {"type": "error", "error": {"type": "sob_meter_upstream_error", "message": str(e)}},
                    status=502,
                )
            try:
                rec.status = up.status
                out_headers = _decode_raw_headers(up.raw_headers)
                rec.response_headers = _pick(out_headers, LOGGED_RESPONSE_HEADERS)
                rec.upstream_request_id = rec.response_headers.get("request-id")
                resp_drop = _hop_by_hop(out_headers) - {"content-length"}
                resp = _PassthroughResponse(
                    status=up.status,
                    reason=up.reason,
                    upstream_header_names={k.lower() for k, _ in out_headers},
                )
                for k, v in out_headers:
                    if k.lower() not in resp_drop:
                        resp.headers.add(k, v)
                is_sse = up.headers.get("Content-Type", "").startswith("text/event-stream")
                rec.stream = rec.stream or is_sse
                decoder = _Decoder(up.headers.get("Content-Encoding"))
                if metered and is_sse:
                    acc = StreamUsageAccumulator()
                await resp.prepare(request)
                async for chunk in up.content.iter_any():
                    if rec.ttfb_s is None:
                        rec.ttfb_s = round(time.perf_counter() - t0, 4)
                    try:
                        await resp.write(chunk)
                    except (ConnectionResetError, aiohttp.ClientConnectionResetError):
                        rec.client_disconnected = True
                        break
                    rec.response_bytes += len(chunk)
                    plain = decoder.feed(chunk)
                    if acc is not None:
                        acc.feed(plain)
                    if acc is None or self.bodies_dir is not None:
                        decoded_resp.extend(plain)
                if not rec.client_disconnected:
                    try:
                        await resp.write_eof()
                    except (ConnectionResetError, aiohttp.ClientConnectionResetError):
                        rec.client_disconnected = True
                if decoder.error:
                    rec.error = decoder.error
                return resp
            finally:
                up.release()
        except asyncio.CancelledError:
            rec.client_disconnected = True
            raise
        finally:
            rec.latency_s = round(time.perf_counter() - t0, 4)
            try:
                if metered:
                    self._fill_usage(rec, acc, bytes(decoded_resp))
                if self.bodies_dir is not None:
                    rec.body_files = {"request": self._save_body(rec, "request", body)}
                    if decoded_resp:
                        rec.body_files["response"] = self._save_body(rec, "response", bytes(decoded_resp))
            finally:
                self._finish(rec)

    def _fill_usage(
        self, rec: MeterRecord, acc: StreamUsageAccumulator | None, decoded: bytes
    ) -> None:
        if rec.status is None or not (200 <= rec.status < 300):
            if rec.status is not None and decoded:
                parsed = parse_json_response(decoded)
                rec.error = rec.error or parsed.error
            return
        if rec.error and rec.error.startswith(("unsupported_content_encoding", "bad_compressed")):
            return
        if acc is not None:
            usage, raw, model, mid = acc.usage(), acc.raw_usage, acc.model, acc.message_id
            rec.usage_complete = acc.complete
            rec.error = rec.error or acc.error
        else:
            parsed = parse_json_response(decoded)
            usage, raw, model, mid = parsed.usage, parsed.raw_usage, parsed.model, parsed.message_id
            rec.usage_complete = parsed.complete
            rec.error = rec.error or parsed.error
        rec.model = model or rec.model
        rec.message_id = mid
        rec.raw_usage = raw
        if usage is None:
            return
        rec.input_tokens = usage.input_tokens
        rec.output_tokens = usage.output_tokens
        rec.cache_read_tokens = usage.cache_read_tokens
        rec.cache_write_tokens = usage.cache_write_tokens
        rec.cache_write_5m_tokens = usage.cache_write_5m_tokens
        rec.cache_write_1h_tokens = usage.cache_write_1h_tokens
        rec.service_tier = usage.service_tier
        rec.speed = usage.speed
        rec.inference_geo = usage.inference_geo
        cost = compute_cost(
            usage,
            rec.model,
            self.price_table,
            request_speed=rec.request_speed,
            request_inference_geo=rec.request_inference_geo,
        )
        rec.cost_usd = cost.cost_usd
        rec.flags = cost.flags
        if self.expected_model is not None:
            seen = {m for m in (rec.request_model, rec.model) if m}
            for m in sorted(seen - {self.expected_model}):
                rec.flags.append(f"model_mismatch:{m}")
