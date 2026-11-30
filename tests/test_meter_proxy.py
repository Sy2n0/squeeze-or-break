import gzip
import json
import socket
import threading
from contextlib import contextmanager
from pathlib import Path

import pytest

from fakes import (
    UPSTREAM_HEADERS,
    FakeUpstream,
    ScriptedResponse,
    gzip_bytes,
    json_message,
    raw_request,
    split_awkwardly,
    streaming_events,
)
from squeeze_or_break.meter import Meter, MeterServer, Tag, aggregate, load_price_table, load_records

ROOT = Path(__file__).resolve().parents[1]
TABLE = load_price_table(ROOT / "configs" / "pricing" / "anthropic.yaml")
HOP = {"connection", "keep-alive", "transfer-encoding", "host", "content-length"}
FAKE_KEY = "sk-ant-api03-THIS_IS_A_FAKE_KEY_0123456789abcdef"

CLIENT_HEADERS = [
    ("Host", "meter.local"),
    ("x-api-key", FAKE_KEY),
    ("Authorization", "Bearer secret-oauth-token-abcdef"),
    ("anthropic-version", "2023-06-01"),
    ("anthropic-beta", "a-beta,b-beta"),
    ("Content-Type", "application/json"),
    ("User-Agent", "claude-cli/9.9 (test)"),
    ("X-Client-Dup", "1"),
    ("X-Client-Dup", "2"),
    ("Accept-Encoding", "gzip"),
]


def end_to_end(headers):
    return [(k.lower(), v) for k, v in headers if k.lower() not in HOP]


@contextmanager
def stack(tmp_path, handler, *, save_bodies=True, monkeypatch=None):
    with FakeUpstream(handler) as up:
        meter = Meter(
            upstream=up.url,
            price_table=TABLE,
            results_dir=tmp_path / "results",
            bodies_dir=tmp_path / "results" / "_bodies" if save_bodies else None,
        )
        with MeterServer(meter) as srv:
            yield up, srv


def body_json(**kw):
    req = {"model": "claude-opus-5-5", "max_tokens": 64,
           "messages": [{"role": "user", "content": f"key is {FAKE_KEY}"}]}
    req.update(kw)
    # deliberately non-standard whitespace and key order: re-serializing would change the bytes
    return json.dumps(req, indent=3, ensure_ascii=False).encode() + "  \n".encode()


TAG = Tag("run1", "task-a", 0)


def stream_handler(payload: bytes, **kw):
    def h(req):
        return ScriptedResponse(
            headers=UPSTREAM_HEADERS + [("Content-Type", "text/event-stream; charset=utf-8")],
            chunks=split_awkwardly(payload), **kw)
    return h


# --- byte-for-byte pass-through -------------------------------------------------


@pytest.mark.parametrize("stream", [True, False])
def test_request_and_response_bytes_pass_through_unchanged(tmp_path, stream):
    payload = streaming_events() if stream else json_message()
    ctype = "text/event-stream; charset=utf-8" if stream else "application/json"
    scripted = ScriptedResponse(headers=UPSTREAM_HEADERS + [("Content-Type", ctype)],
                                chunks=split_awkwardly(payload), chunked=stream)
    body = body_json(stream=stream)
    target = TAG.path_prefix + "/v1/messages?beta=true&x=%2F"
    with stack(tmp_path, lambda r: scripted) as (up, srv):
        sock, resp = raw_request(srv.port, "POST", target, CLIENT_HEADERS, body)
        got = resp.read()
        sock.close()
        srv.meter.wait_idle()

    # request: only the tag is removed; path, query, headers (order and duplicates) and body bytes are identical
    sent = up.received[0]
    assert sent.method == "POST"
    assert sent.target == "/v1/messages?beta=true&x=%2F"
    assert sent.body == body
    assert end_to_end(sent.headers) == end_to_end(CLIENT_HEADERS)
    assert sent.header("x-api-key") == FAKE_KEY  # the key still goes upstream unchanged

    # response: status, headers (order and duplicates) and body bytes are identical
    assert resp.status == 200 and resp.reason == "OK"
    assert end_to_end(resp.getheaders()) == end_to_end(scripted.headers)
    assert got == scripted.body


@pytest.mark.parametrize("chunked", [True, False])
def test_proxy_adds_no_headers_the_upstream_did_not_send(tmp_path, chunked):
    # upstream response without Date/Server/Content-Type. aiohttp defaults must not slip in.
    scripted = ScriptedResponse(headers=[("X-Only", "1")], chunks=[json_message()], chunked=chunked)
    with stack(tmp_path, lambda r: scripted) as (up, srv):
        sock, resp = raw_request(srv.port, "POST", TAG.path_prefix + "/v1/messages",
                                 CLIENT_HEADERS, body_json())
        got = resp.read()
        sock.close()
    assert end_to_end(resp.getheaders()) == [("x-only", "1")]
    assert got == scripted.body


def test_gzip_response_passes_compressed_and_is_still_metered(tmp_path):
    compressed = gzip_bytes(streaming_events())
    scripted = ScriptedResponse(
        headers=UPSTREAM_HEADERS + [("Content-Type", "text/event-stream"), ("Content-Encoding", "gzip")],
        chunks=split_awkwardly(compressed))
    with stack(tmp_path, lambda r: scripted) as (up, srv):
        sock, resp = raw_request(srv.port, "POST", TAG.path_prefix + "/v1/messages",
                                 CLIENT_HEADERS, body_json(stream=True))
        got = resp.read()
        sock.close()
        srv.meter.wait_idle()
        rec = srv.meter.records_for(TAG)[0]
    assert got == compressed  # not decoded, passed as-is
    assert resp.getheader("Content-Encoding") == "gzip"
    assert rec.usage_complete and rec.output_tokens == 15 and rec.cache_read_tokens == 5000


@pytest.mark.parametrize("status,reason", [(400, "Bad Request"), (529, "Overloaded")])
def test_error_responses_pass_through(tmp_path, status, reason):
    err = b'{"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}'
    scripted = ScriptedResponse(status=status, reason=reason,
                                headers=UPSTREAM_HEADERS + [("Content-Type", "application/json")],
                                chunks=[err], chunked=False)
    with stack(tmp_path, lambda r: scripted) as (up, srv):
        sock, resp = raw_request(srv.port, "POST", TAG.path_prefix + "/v1/messages",
                                 CLIENT_HEADERS, body_json())
        got = resp.read()
        sock.close()
        srv.meter.wait_idle()
        rec = srv.meter.records_for(TAG)[0]
    assert (resp.status, got) == (status, err)
    assert rec.status == status and rec.cost_usd is None
    assert "http_status:%d" % status in aggregate([rec]).warnings


def test_streaming_is_forwarded_immediately_not_buffered(tmp_path):
    gate = threading.Event()
    payload = streaming_events()
    first = payload[:40]
    scripted = ScriptedResponse(headers=UPSTREAM_HEADERS + [("Content-Type", "text/event-stream")],
                                chunks=[first, payload[40:]], gate_after=0, gate=gate)
    with stack(tmp_path, lambda r: scripted) as (up, srv):
        sock, resp = raw_request(srv.port, "POST", TAG.path_prefix + "/v1/messages",
                                 CLIENT_HEADERS, body_json(stream=True), timeout=5)
        # the upstream sends only the first chunk and stalls. If the meter buffered, this would time out.
        assert resp.read1(len(first)) == first
        gate.set()
        rest = resp.read()
        sock.close()
    assert first + rest == payload


def test_client_disconnect_mid_stream_is_recorded(tmp_path):
    gate = threading.Event()
    payload = streaming_events()
    # ping padding long enough not to fit in OS buffers after the disconnect; message_stop only once at the very end
    pad = b'event: ping\ndata: {"type": "ping"}\n\n' * 2000
    scripted = ScriptedResponse(headers=UPSTREAM_HEADERS + [("Content-Type", "text/event-stream")],
                                chunks=[payload[:60]] + [pad] * 50 + [payload[60:]],
                                gate_after=0, gate=gate)
    with stack(tmp_path, lambda r: scripted) as (up, srv):
        sock, resp = raw_request(srv.port, "POST", TAG.path_prefix + "/v1/messages",
                                 CLIENT_HEADERS, body_json(stream=True), timeout=5)
        resp.read1(10)
        # while http.client's makefile is alive, sock.close() alone does not close the connection
        sock.shutdown(socket.SHUT_RDWR)
        resp.close()
        sock.close()
        gate.set()
        assert srv.meter.wait_idle(10)
        rec = srv.meter.records_for(TAG)[0]
    assert rec.client_disconnected
    assert not rec.usage_complete
    assert rec.response_bytes < len(scripted.body)
    w = aggregate([rec]).warnings
    assert "usage_incomplete" in w and "client_disconnected" in w


# --- what is recorded ---------------------------------------------------------


def test_stream_record_fields_and_cost(tmp_path):
    payload = streaming_events(deltas=[{"output_tokens": 10}, {"output_tokens": 30}])
    with stack(tmp_path, stream_handler(payload)) as (up, srv):
        sock, resp = raw_request(srv.port, "POST", TAG.path_prefix + "/v1/messages",
                                 CLIENT_HEADERS, body_json(stream=True))
        resp.read()
        sock.close()
        srv.meter.wait_idle()
        rec = srv.meter.records_for(TAG)[0]
    assert rec.metered and rec.stream and rec.usage_complete
    assert (rec.input_tokens, rec.output_tokens) == (25, 30)
    assert (rec.cache_write_tokens, rec.cache_write_5m_tokens, rec.cache_read_tokens) == (1000, 1000, 5000)
    assert rec.model == "claude-opus-5-5" and rec.upstream_request_id == "req_fake_123"
    expected = (25 * 4.00 + 1000 * 5.00 + 5000 * 0.20 + 30 * 20.00) / 1e6
    assert rec.cost_usd == pytest.approx(expected)
    assert rec.pricing_as_of == "2026-11-29"
    # the record on disk has the same content
    disk = load_records(tmp_path / "results" / "run1" / "meter.jsonl")
    assert disk[0].cost_usd == rec.cost_usd


def test_count_tokens_and_other_paths_are_not_metered(tmp_path):
    def h(req):
        return ScriptedResponse(headers=[("Content-Type", "application/json")],
                                chunks=[b'{"input_tokens": 12345}'], chunked=False)
    with stack(tmp_path, h) as (up, srv):
        for path in ("/v1/messages/count_tokens", "/v1/models"):
            method = "POST" if "count" in path else "GET"
            sock, resp = raw_request(srv.port, method, TAG.path_prefix + path, CLIENT_HEADERS,
                                     body_json() if method == "POST" else b"")
            resp.read()
            sock.close()
        srv.meter.wait_idle()
        recs = srv.meter.records_for(TAG)
    assert [r.path for r in recs] == ["/v1/messages/count_tokens", "/v1/models"]
    assert not any(r.metered for r in recs)
    assert aggregate(recs).api_requests == 0 and aggregate(recs).input_tokens == 0


def test_nonstandard_request_is_flagged(tmp_path):
    with stack(tmp_path, stream_handler(streaming_events())) as (up, srv):
        sock, resp = raw_request(srv.port, "POST", TAG.path_prefix + "/v1/messages",
                                 CLIENT_HEADERS, body_json(stream=True, speed="fast",
                                                           inference_geo="us"))
        resp.read()
        sock.close()
        srv.meter.wait_idle()
        rec = srv.meter.records_for(TAG)[0]
    assert rec.cost_usd is None
    assert "nonstandard_speed:fast" in rec.flags and "nonstandard_inference_geo:us" in rec.flags


# --- separating runs and tasks -----------------------------------------------


def test_current_tag_used_when_path_is_untagged(tmp_path):
    other = Tag("run1", "task-b", 2)
    with stack(tmp_path, stream_handler(streaming_events())) as (up, srv):
        srv.set_tag(other)
        sock, resp = raw_request(srv.port, "POST", "/v1/messages", CLIENT_HEADERS,
                                 body_json(stream=True))
        resp.read()
        sock.close()
        srv.meter.wait_idle()
        assert len(srv.meter.records_for(other)) == 1
    assert up.received[0].target == "/v1/messages"


def test_concurrent_streams_are_attributed_to_their_own_tags(tmp_path):
    gates = {"a": threading.Event(), "b": threading.Event()}

    def h(req):
        which = "a" if "who-a" in req.body.decode() else "b"
        out = 100 if which == "a" else 200
        payload = streaming_events(deltas=[{"output_tokens": out}])
        return ScriptedResponse(headers=[("Content-Type", "text/event-stream")],
                                chunks=[payload[:50], payload[50:]], gate_after=0, gate=gates[which])

    tags = {"a": Tag("run1", "task-a", 0), "b": Tag("run1", "task-b", 0)}
    with stack(tmp_path, h) as (up, srv):
        socks = {}
        for w in ("a", "b"):
            socks[w] = raw_request(srv.port, "POST", tags[w].path_prefix + "/v1/messages",
                                   CLIENT_HEADERS, body_json(stream=True, metadata={"user_id": f"who-{w}"}))
        gates["b"].set()
        socks["b"][1].read()
        gates["a"].set()
        socks["a"][1].read()
        for s, _ in socks.values():
            s.close()
        srv.meter.wait_idle()
        assert aggregate(srv.meter.records_for(tags["a"])).output_tokens == 100
        assert aggregate(srv.meter.records_for(tags["b"])).output_tokens == 200


# --- keys never exposed, and body saving ----------------------------------------


def test_api_key_never_written_and_bodies_are_gzipped_separately(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", FAKE_KEY)
    with stack(tmp_path, stream_handler(streaming_events())) as (up, srv):
        sock, resp = raw_request(srv.port, "POST", TAG.path_prefix + "/v1/messages",
                                 CLIENT_HEADERS, body_json(stream=True))
        resp.read()
        sock.close()
        srv.meter.wait_idle()
        rec = srv.meter.records_for(TAG)[0]

    results = tmp_path / "results"
    # bodies only under _bodies/, gzipped
    assert set(rec.body_files) == {"request", "response"}
    for p in rec.body_files.values():
        assert Path(p).is_relative_to(results / "_bodies") and p.endswith(".gz")
        gzip.decompress(Path(p).read_bytes())
    public = [p for p in results.rglob("*") if p.is_file() and "_bodies" not in p.parts]
    assert public and not any(p.suffix == ".gz" for p in public)

    # no file (including after decompression) contains the raw key or token
    for p in results.rglob("*"):
        if p.is_file():
            data = p.read_bytes()
            if p.suffix == ".gz":
                data = gzip.decompress(data)
            text = data.decode("utf-8", errors="replace")
            assert FAKE_KEY not in text, p
            assert "secret-oauth-token-abcdef" not in text, p
    assert "x-api-key" not in rec.request_headers and "authorization" not in rec.request_headers
    assert rec.request_headers["anthropic-version"] == "2023-06-01"


def test_save_bodies_off(tmp_path):
    with stack(tmp_path, stream_handler(streaming_events()), save_bodies=False) as (up, srv):
        sock, resp = raw_request(srv.port, "POST", TAG.path_prefix + "/v1/messages",
                                 CLIENT_HEADERS, body_json(stream=True))
        resp.read()
        sock.close()
        srv.meter.wait_idle()
        assert srv.meter.records_for(TAG)[0].body_files is None
    assert not (tmp_path / "results" / "_bodies").exists()


def test_upstream_down_returns_502_and_records_error(tmp_path):
    meter = Meter(upstream="http://127.0.0.1:1", price_table=TABLE, results_dir=tmp_path)
    with MeterServer(meter) as srv:
        sock, resp = raw_request(srv.port, "POST", TAG.path_prefix + "/v1/messages",
                                 CLIENT_HEADERS, body_json())
        resp.read()
        sock.close()
        srv.meter.wait_idle()
        rec = srv.meter.records_for(TAG)[0]
    assert resp.status == 502
    assert rec.error.startswith("upstream_connect_error")


@pytest.mark.parametrize("encoding", ["br", "zstd", "gzip, br"])
def test_br_and_zstd_responses_pass_through_and_are_metered(tmp_path, encoding):
    # Claude Code sends Accept-Encoding: gzip, deflate, br, zstd (observed). Only the copy is decoded for reading.
    import brotli
    import zstandard

    raw = streaming_events()
    enc = {"br": brotli.compress, "zstd": zstandard.ZstdCompressor().compress, "gzip": gzip_bytes}
    data = raw
    for e in [x.strip() for x in encoding.split(",")]:
        data = enc[e](data)
    scripted = ScriptedResponse(
        headers=UPSTREAM_HEADERS + [("Content-Type", "text/event-stream"), ("Content-Encoding", encoding)],
        chunks=split_awkwardly(data))
    with stack(tmp_path, lambda r: scripted) as (up, srv):
        sock, resp = raw_request(srv.port, "POST", TAG.path_prefix + "/v1/messages",
                                 CLIENT_HEADERS, body_json(stream=True))
        got = resp.read()
        sock.close()
        srv.meter.wait_idle()
        rec = srv.meter.records_for(TAG)[0]
    assert got == data  # the compressed bytes unchanged
    assert rec.error is None and rec.usage_complete
    assert (rec.output_tokens, rec.cache_read_tokens) == (15, 5000)


def test_unknown_encoding_passes_through_with_warning(tmp_path):
    scripted = ScriptedResponse(
        headers=[("Content-Type", "text/event-stream"), ("Content-Encoding", "x-weird")],
        chunks=[b"\x00\x01opaque"])
    with stack(tmp_path, lambda r: scripted) as (up, srv):
        sock, resp = raw_request(srv.port, "POST", TAG.path_prefix + "/v1/messages",
                                 CLIENT_HEADERS, body_json(stream=True))
        got = resp.read()
        sock.close()
        srv.meter.wait_idle()
        rec = srv.meter.records_for(TAG)[0]
    assert got == b"\x00\x01opaque"
    assert rec.error == "unsupported_content_encoding:x-weird"
    assert "usage_incomplete" in aggregate([rec]).warnings


def test_model_mismatch_is_flagged(tmp_path):
    with FakeUpstream(stream_handler(streaming_events(model="claude-opus-5-5"))) as up:
        meter = Meter(upstream=up.url, price_table=TABLE, results_dir=tmp_path,
                      expected_model="claude-haiku-5-5")
        with MeterServer(meter) as srv:
            sock, resp = raw_request(srv.port, "POST", TAG.path_prefix + "/v1/messages",
                                     CLIENT_HEADERS, body_json(stream=True, model="claude-sonnet-5-5"))
            resp.read()
            sock.close()
            srv.meter.wait_idle()
            rec = srv.meter.records_for(TAG)[0]
    assert "model_mismatch:claude-opus-5-5" in rec.flags
    assert "model_mismatch:claude-sonnet-5-5" in rec.flags
