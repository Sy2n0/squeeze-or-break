import json

import pytest

from fakes import split_awkwardly, sse, streaming_events
from squeeze_or_break.meter.sse import SSEEvent, SSEParser
from squeeze_or_break.meter.usage import (
    StreamUsageAccumulator,
    Usage,
    merge_delta_usage,
    parse_json_response,
)


def parse_all(chunks):
    p = SSEParser()
    out = []
    for c in chunks:
        out.extend(p.feed(c))
    return out


# --- SSE parser ----------------------------------------------------------------


def test_sse_basic_and_multiline_data_and_comments():
    raw = b": comment\nevent: a\ndata: x\ndata: y\n\ndata: only\n\n"
    assert parse_all([raw]) == [SSEEvent("a", "x\ny"), SSEEvent("message", "only")]


@pytest.mark.parametrize("eol", [b"\n", b"\r\n", b"\r"])
def test_sse_line_endings(eol):
    raw = b"event: e" + eol + b"data: {}" + eol + eol
    assert parse_all([raw]) == [SSEEvent("e", "{}")]


def test_sse_crlf_split_across_chunks_is_one_line_end():
    assert parse_all([b"data: 1\r", b"\n\r", b"\n"]) == [SSEEvent("message", "1")]


def test_sse_any_split_gives_same_events():
    raw = streaming_events().replace(b"\n", b"\r\n")
    whole = parse_all([raw])
    assert parse_all(split_awkwardly(raw)) == whole
    assert parse_all([bytes([b]) for b in raw]) == whole  # one byte at a time
    assert any("☃ 🌍" in e.data for e in whole)  # cutting mid UTF-8 character does not corrupt it


# --- usage merging --------------------------------------------------------------


def test_merge_delta_overwrites_non_null_and_keeps_missing():
    base = {"input_tokens": 10, "output_tokens": 1, "cache_read_input_tokens": 5}
    out = merge_delta_usage(base, {"output_tokens": 40, "input_tokens": None})
    assert out == {"input_tokens": 10, "output_tokens": 40, "cache_read_input_tokens": 5}


def feed(raw: bytes) -> StreamUsageAccumulator:
    acc = StreamUsageAccumulator()
    for c in split_awkwardly(raw):
        acc.feed(c)
    return acc


def test_multiple_message_deltas_are_cumulative_not_summed():
    acc = feed(streaming_events(deltas=[{"output_tokens": 10}, {"output_tokens": 30}]))
    u = acc.usage()
    assert acc.complete
    assert u.output_tokens == 30  # would be 41 (1+10+30) if added up
    assert u.input_tokens == 25 and u.cache_read_tokens == 5000 and u.cache_write_tokens == 1000
    assert (u.cache_write_5m_tokens, u.cache_write_1h_tokens) == (1000, 0)


def test_delta_can_update_input_and_cache_fields():
    # with server tool use, input_tokens changes in the delta, as in the docs' example
    acc = feed(streaming_events(deltas=[{"input_tokens": 10682, "cache_read_input_tokens": 0,
                                         "cache_creation_input_tokens": 0, "output_tokens": 510,
                                         "server_tool_use": {"web_search_requests": 1}}]))
    u = acc.usage()
    assert (u.input_tokens, u.output_tokens, u.cache_read_tokens, u.cache_write_tokens) == (
        10682, 510, 0, 0)
    assert acc.raw_usage["server_tool_use"] == {"web_search_requests": 1}


def test_unknown_events_and_ping_are_ignored():
    extra = [sse("brand_new_event", {"type": "brand_new_event", "usage": {"output_tokens": 999}})]
    u = feed(streaming_events(extra=extra)).usage()
    assert u.output_tokens == 15


def test_error_event_and_missing_stop():
    extra = [sse("error", {"type": "error", "error": {"type": "overloaded_error", "message": "x"}})]
    acc = feed(streaming_events(extra=extra, stop=False))
    assert acc.error == "stream_error:overloaded_error"
    assert not acc.complete


def test_no_message_start_means_no_usage():
    acc = feed(sse("ping", {"type": "ping"}))
    assert acc.usage() is None


def test_parse_json_response():
    body = json.dumps({"type": "message", "model": "m", "id": "x",
                       "usage": {"input_tokens": 3, "output_tokens": 4}}).encode()
    p = parse_json_response(body)
    assert p.complete and p.usage == Usage(input_tokens=3, output_tokens=4)
    assert p.usage.cache_write_5m_tokens is None  # None without the breakdown
    err = parse_json_response(b'{"type":"error","error":{"type":"overloaded_error"}}')
    assert err.error == "api_error:overloaded_error" and err.usage is None
    assert parse_json_response(b"not json").error == "bad_json_response"
