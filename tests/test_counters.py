"""Swappable token counters and per-counter caches."""

import json
from pathlib import Path

import pytest

from fakes import FakeUpstream, ScriptedResponse
from squeeze_or_break.counters import (
    AnthropicCounter,
    BytesCounter,
    Counter,
    CounterError,
    CounterSet,
    TiktokenCounter,
    TokenCache,
    load_counters,
)

ROOT = Path(__file__).resolve().parents[1]
O200K = dict(encoding="o200k_base",
             url="https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken",
             sha256="446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d")
VOCAB = ROOT / ".sob/cache/tiktoken"
needs_vocab = pytest.mark.skipif(not (VOCAB / "o200k_base.tiktoken").is_file(),
                                 reason="run `sob tokens fetch`")


class CallCounter(Counter):
    kind = "approx"

    def __init__(self, cid):
        self.name, self._id, self.calls = cid, cid, 0

    @property
    def id(self):
        return self._id

    @property
    def label(self):
        return f"{self._id} (not Claude's tokenizer, approximate)"

    def count(self, text):
        self.calls += 1
        return len(text.split())


def test_bytes_counter():
    c = BytesCounter()
    assert c.count("héllo") == 6 and c.kind == "exact" and not c.cacheable


def test_cache_is_separate_per_counter_and_avoids_recount(tmp_path):
    a, b = CallCounter("tok-a@1"), CallCounter("tok-b@2")
    cs = CounterSet(a, [b], tmp_path)
    assert cs.counts("one two three") == {"tok-a@1": 3, "tok-b@2": 3}
    cs.counts("one two three")
    assert (a.calls, b.calls) == (1, 1)  # the second time comes from the cache
    cs.save()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["tok-a@1.jsonl", "tok-b@2.jsonl"]
    # reading again gives the same values, and values of different counters never mix
    cache = TokenCache(tmp_path, "tok-a@1")
    assert list(cache.data.values()) == [3]
    a2 = CallCounter("tok-a@1")
    assert CounterSet(a2, [], tmp_path).counts("one two three") == {"tok-a@1": 3} and a2.calls == 0


def test_cache_file_is_sorted_and_stable(tmp_path):
    cs = CounterSet(CallCounter("t@1"), [], tmp_path)
    for t in ("b b", "a", "c c c"):
        cs.counts(t)
    cs.save()
    lines = (tmp_path / "t@1.jsonl").read_text().splitlines()
    assert lines == sorted(lines) and all(set(json.loads(l)) == {"sha256", "count"} for l in lines)


def test_tiktoken_missing_vocab_is_an_error_not_a_download(tmp_path):
    c = TiktokenCounter("tiktoken-o200k_base", vocab_dir=tmp_path, **O200K)
    with pytest.raises(CounterError, match="sob tokens fetch"):
        c.count("hello")


def test_tiktoken_wrong_vocab_hash_is_an_error(tmp_path):
    (tmp_path / "o200k_base.tiktoken").write_bytes(b"not the real file")
    c = TiktokenCounter("tiktoken-o200k_base", vocab_dir=tmp_path, **O200K)
    with pytest.raises(CounterError, match="sha256 mismatch"):
        c.count("hello")


@needs_vocab
def test_tiktoken_counter_id_label_and_values():
    import tiktoken

    c = TiktokenCounter("tiktoken-o200k_base", vocab_dir=VOCAB, **O200K)
    assert c.id == f"tiktoken-o200k_base@{tiktoken.__version__}"
    assert "not Claude's tokenizer" in c.label and c.kind == "approx"
    assert c.count("hello world") == 2
    assert c.count("<|endoftext|>") > 1  # special-token strings are counted as plain text
    assert c.count("même entrée ☃") == c.count("même entrée ☃")


@needs_vocab
def test_tiktoken_refuses_a_different_url():
    c = TiktokenCounter("x", vocab_dir=VOCAB, **{**O200K, "url": "https://example.invalid/o200k.tiktoken"})
    with pytest.raises(CounterError, match="config pins"):
        c.count("hello")


def _count_server(per_char=1, overhead=7):
    def h(req):
        body = json.loads(req.body)
        text = body["messages"][0]["content"]
        n = overhead + len(text) * per_char
        return ScriptedResponse(headers=[("Content-Type", "application/json")],
                                chunks=[json.dumps({"input_tokens": n}).encode()], chunked=False)
    return h


def test_anthropic_counter_subtracts_message_overhead(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-COUNTER_FAKE_000000000")
    with FakeUpstream(_count_server()) as up:
        c = AnthropicCounter("anthropic-claude-sonnet-5-5", "claude-sonnet-5-5", base_url=up.url)
        assert c.count("abcd") == 4  # (7+4) - ((7+1) - 1)
        assert c.id == "anthropic-count-tokens@claude-sonnet-5-5" and c.kind == "estimate"
        assert len(up.received) == 2  # the overhead is measured only once
        c.count("xyz")
        assert len(up.received) == 3


def test_anthropic_counter_error_is_raised(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(CounterError, match="missing_api_key"):
        AnthropicCounter("a", "claude-sonnet-5-5").count("x")


def test_config_defaults_and_headline_swap():
    cs = load_counters(root=ROOT)
    assert cs.headline.name == "tiktoken-o200k_base" and cs.headline.kind == "approx"
    assert [c.name for c in cs.secondary] == ["utf8-bytes"]
    swapped = load_counters(root=ROOT, headline="anthropic-claude-sonnet-5-5")
    assert swapped.headline.kind == "estimate"
    assert swapped.headline.id == "anthropic-count-tokens@claude-sonnet-5-5"
    with pytest.raises(CounterError):
        load_counters(root=ROOT, headline="nope")


@needs_vocab
def test_committed_token_cache_matches_recount():
    from squeeze_or_break.corpus import load_corpus
    from squeeze_or_break.counters import sha256_text

    cs = load_counters(root=ROOT)
    cache = TokenCache(cs.cache_dir, cs.headline.id)
    samples = load_corpus(ROOT / "corpus/samples")
    for s in samples:
        assert cache.data[sha256_text(s.output)] == cs.headline.count(s.output), s.sample_id
