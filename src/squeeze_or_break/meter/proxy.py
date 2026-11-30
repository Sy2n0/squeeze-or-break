"""Metering proxy. Passes requests and responses through unchanged while recording usage.

Pass-through rules
- Request: method, path (+query), end-to-end headers (order and duplicates included), and body bytes are sent as-is.
  Exceptions: the tag path prefix (`/_sob/...`) is removed; Host and hop-by-hop headers are recreated per hop as HTTP requires.
- Response: status code, end-to-end headers and body bytes are streamed through unchanged as they arrive.
  Content-Encoding (gzip etc.) is not decoded either. Parsing works on a decoded copy.

Recording rules
- Only `POST /v1/messages` is counted for tokens and cost. (`/v1/messages/count_tokens` is free, so it is excluded.)
- Only allowlisted headers are recorded. x-api-key, authorization and the like are never recorded.
- With body saving on, a masked copy is gzipped into `bodies_dir` (local debugging only, separate from public results).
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
        "content-length",  # on the request side the body is the same, so the same value is recomputed
    }
)
LOGGED_REQUEST_HEADERS = ("anthropic-version", "anthropic-beta", "content-type", "user-agent")
LOGGED_RESPONSE_HEADERS = ("content-type", "content-encoding", "request-id")
# Headers the aiohttp client adds by itself. Block them unless the original request had them.
CLIENT_AUTO_HEADERS = ("User-Agent", "Accept", "Accept-Encoding", "Content-Type")

METERED_PATH = "/v1/messages"


class _PassthroughResponse(web.StreamResponse):
    """Stop aiohttp from adding default Content-Type/Date/Server headers the upstream did not send.

    This relies on an aiohttp internal method (_prepare_headers); if a new version changes its behavior,
    the header comparison test in tests/test_meter_proxy.py catches it.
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
    """Incremental decoder for one Content-Encoding. None for unknown formats."""
    if enc in ("gzip", "x-gzip"):
        return zlib.decompressobj(16 + zlib.MAX_WBITS).decompress
    if enc == "deflate":
        return zlib.decompressobj().decompress
    if enc == "br":
        # Claude Code sends Accept-Encoding: gzip, deflate, br, zstd (observed)
        return brotli.Decompressor().process
    if enc == "zstd":
        return zstandard.ZstdDecompressor().decompressobj().decompress
    return None


class _Decoder:
    """Incremental Content-Encoding decoder (used only on the parsing copy; forwarded bytes are untouched)."""

    _ERRORS = (zlib.error, brotli.error, zstandard.ZstdError)

    def __init__(self, encoding: str | None) -> None:
        self.error: str | None = None
        # When applied several times ("gzip, br"), decode in reverse order of application (RFC 9110 8.4)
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
        self.expected_model = expected_model  # if different, the request gets a model_mismatch flag
        self.upstream = URL(upstream.rstrip("/"))
        self.price_table = price_table
        self.results_dir = Path(results_dir)
        self.bodies_dir = Path(bodies_dir) if bodies_dir else None
        self.current_tag: Tag | None = None  # tag used when the path carries none (set by the runner)
        self.records: list[MeterRecord] = []
        self._seq = 0
        self._lock = threading.Lock()
        self._idle = threading.Condition(self._lock)
        self._inflight = 0
        self._session: aiohttp.ClientSession | None = None

    # --- lifecycle (called inside the event loop) -------------------------------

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

    # --- API used from the synchronous side (runner) ------------------------------

    def records_for(self, tag: Tag) -> list[MeterRecord]:
        with self._lock:
            return [r for r in self.records if r.tag == tag]

    def wait_idle(self, timeout: float = 10.0) -> bool:
        """Wait until records of all in-flight requests are written."""
        with self._idle:
            return self._idle.wait_for(lambda: self._inflight == 0, timeout)

    # --- request handling -------------------------------------------------------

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
