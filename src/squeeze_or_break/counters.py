"""Swappable token counters with a cache per counter.

Counter kinds (kind)
- exact:    exact by definition, like byte counts
- approx:   an approximation that is not Claude's tokenizer (tiktoken o200k_base)
- estimate: the Anthropic token counting API (documented as an "estimate")

Counter ids include the version and model (e.g. tiktoken-o200k_base@0.14.0). Each id has its own cache file, so
values never mix when the tokenizer or model changes.

Offline rule: tiktoken vocab files are downloaded only by `sob tokens fetch`. If the file is missing or its hash differs
when counting, nothing is downloaded silently; counting stops with an error (fail-closed).
"""

from __future__ import annotations

import hashlib
import json
import os
import urllib.request
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

DEFAULT_CONFIG = Path("configs/tokens.yaml")
APPROX_NOTE = "not Claude's tokenizer"


class CounterError(RuntimeError):
    pass


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class Counter(ABC):
    name: str  # config name (e.g. tiktoken-o200k_base)
    kind: str  # exact | approx | estimate
    cacheable: bool = True

    @property
    @abstractmethod
    def id(self) -> str: ...

    @property
    @abstractmethod
    def label(self) -> str: ...

    @abstractmethod
    def count(self, text: str) -> int: ...

    def describe(self) -> dict[str, Any]:
        return {"name": self.name, "id": self.id, "kind": self.kind, "label": self.label}


class BytesCounter(Counter):
    kind = "exact"
    cacheable = False  # trivial to compute

    def __init__(self, name: str = "utf8-bytes") -> None:
        self.name = name

    @property
    def id(self) -> str:
        return "utf8-bytes"

    @property
    def label(self) -> str:
        return "UTF-8 bytes"

    def count(self, text: str) -> int:
        return len(text.encode("utf-8"))


class TiktokenCounter(Counter):
    kind = "approx"

    def __init__(self, name: str, encoding: str, url: str, sha256: str, vocab_dir: Path) -> None:
        self.name, self.encoding, self.url, self.sha256 = name, encoding, url, sha256
        self.vocab_dir = Path(vocab_dir)
        self._enc = None

    @property
    def id(self) -> str:
        import tiktoken

        return f"tiktoken-{self.encoding}@{tiktoken.__version__}"

    @property
    def label(self) -> str:
        return f"{self.encoding} ({APPROX_NOTE}, approximate)"

    @property
    def vocab_path(self) -> Path:
        return self.vocab_dir / f"{self.encoding}.tiktoken"

    def fetch(self) -> Path:
        """Download the vocab file (the only step that needs the network). Not saved if the sha256 differs."""
        with urllib.request.urlopen(self.url, timeout=120) as r:
            data = r.read()
        got = hashlib.sha256(data).hexdigest()
        if got != self.sha256:
            raise CounterError(f"{self.url}: sha256 {got} != pinned {self.sha256}")
        self.vocab_path.parent.mkdir(parents=True, exist_ok=True)
        self.vocab_path.write_bytes(data)
        return self.vocab_path

    def _encoding(self):
        if self._enc is not None:
            return self._enc
        p = self.vocab_path
        if not p.is_file():
            raise CounterError(f"{p} not found; run `sob tokens fetch` (no silent download)")
        if hashlib.sha256(p.read_bytes()).hexdigest() != self.sha256:
            raise CounterError(f"{p}: sha256 mismatch with configs/tokens.yaml")
        import tiktoken
        from tiktoken_ext import openai_public

        ctor = getattr(openai_public, self.encoding, None)
        if ctor is None:
            raise CounterError(f"tiktoken has no encoding {self.encoding!r}")
        real_loader = openai_public.load_tiktoken_bpe

        def local_loader(blobpath: str, expected_hash: str | None = None):
            # Keep the official definition (regex, special tokens); only the vocab file location becomes the local cache.
            if blobpath != self.url or (expected_hash and expected_hash != self.sha256):
                raise CounterError(f"tiktoken asked for {blobpath}; config pins {self.url}")
            return real_loader(str(p), expected_hash=expected_hash)

        openai_public.load_tiktoken_bpe = local_loader
        # A local file is read, so tiktoken's own cache is not used (an empty value disables it). This avoids writing to
        # TIKTOKEN_CACHE_DIR from the environment (e.g. a read-only folder a tool image sets for the tool).
        old_cache = os.environ.get("TIKTOKEN_CACHE_DIR")
        os.environ["TIKTOKEN_CACHE_DIR"] = ""
        try:
            self._enc = tiktoken.Encoding(**ctor())
        finally:
            openai_public.load_tiktoken_bpe = real_loader
            if old_cache is None:
                os.environ.pop("TIKTOKEN_CACHE_DIR", None)
            else:
                os.environ["TIKTOKEN_CACHE_DIR"] = old_cache
        return self._enc

    def count(self, text: str) -> int:
        # Samples are command output. Special-token strings in them are counted as plain text.
        return len(self._encoding().encode(text, disallowed_special=()))


class AnthropicCounter(Counter):
    """Anthropic token counting API. It only counts messages, so the tokens of the message format are subtracted.

    count(text) = count_tokens([user: text]) - overhead
    overhead    = count_tokens([user: "."]) - 1   (the single "." counts as 1 token; the rest is the format)
    """

    kind = "estimate"

    def __init__(self, name: str, model: str, base_url: str = "https://api.anthropic.com") -> None:
        self.name, self.model, self.base_url = name, model, base_url
        self._overhead: int | None = None

    @property
    def id(self) -> str:
        return f"anthropic-count-tokens@{self.model}"

    @property
    def label(self) -> str:
        return f"Anthropic token counting API, {self.model} (estimate)"

    def _raw(self, text: str) -> int:
        from .tokens import count_tokens

        r = count_tokens([{"role": "user", "content": text}], model=self.model, base_url=self.base_url)
        if not r.ok or r.input_tokens is None:
            raise CounterError(f"count_tokens failed: {r.status} {r.error_type}: {r.error_message}")
        return r.input_tokens

    def overhead(self) -> int:
        if self._overhead is None:
            self._overhead = self._raw(".") - 1
        return self._overhead

    def count(self, text: str) -> int:
        return max(0, self._raw(text) - self.overhead())


class TokenCache:
    """Cache of one counter: <cache_dir>/<counter id>.jsonl, one {sha256, count} per line."""

    def __init__(self, cache_dir: Path, counter_id: str) -> None:
        self.path = Path(cache_dir) / f"{counter_id}.jsonl"
        self.data: dict[str, int] = {}
        self.dirty = False
        if self.path.is_file():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    d = json.loads(line)
                    self.data[d["sha256"]] = int(d["count"])

    def save(self) -> None:
        if not self.dirty:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # Other measurements (other tool images) may write the same cache at the same time. Merge with the latest file on disk, then replace it.
        merged = dict(self.data)
        if self.path.is_file():
            for line in self.path.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    rec = json.loads(line)
                    if merged.setdefault(rec["sha256"], rec["count"]) != rec["count"]:
                        raise ValueError(f"token cache conflict for {rec['sha256']} in {self.path}")
        self.data = merged
        lines = [json.dumps({"sha256": k, "count": v}) for k, v in sorted(merged.items())]
        tmp = self.path.with_name(f"{self.path.name}.{os.getpid()}.tmp")
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        os.replace(tmp, self.path)
        self.dirty = False


@dataclass
class CounterSet:
    headline: Counter
    secondary: list[Counter]
    cache_dir: Path

    def __post_init__(self) -> None:
        self._caches: dict[str, TokenCache] = {}

    @property
    def all(self) -> list[Counter]:
        return [self.headline, *self.secondary]

    def count(self, counter: Counter, text: str) -> int:
        if not counter.cacheable:
            return counter.count(text)
        cache = self._caches.setdefault(counter.id, TokenCache(self.cache_dir, counter.id))
        key = sha256_text(text)
        if key not in cache.data:
            cache.data[key] = counter.count(text)
            cache.dirty = True
        return cache.data[key]

    def counts(self, text: str) -> dict[str, int]:
        return {c.id: self.count(c, text) for c in self.all}

    def save(self) -> None:
        for c in self._caches.values():
            c.save()

    def describe(self) -> dict[str, Any]:
        return {"headline": self.headline.describe(), "secondary": [c.describe() for c in self.secondary]}


def build_counter(name: str, spec: dict[str, Any], vocab_dir: Path) -> Counter:
    t = spec.get("type")
    if t == "bytes":
        return BytesCounter(name)
    if t == "tiktoken":
        return TiktokenCounter(name, spec["encoding"], spec["url"], spec["sha256"], vocab_dir)
    if t == "anthropic":
        return AnthropicCounter(name, spec["model"], spec.get("base_url", "https://api.anthropic.com"))
    raise CounterError(f"unknown counter type {t!r} for {name}")


def load_counters(path: Path = DEFAULT_CONFIG, *, headline: str | None = None,
                  root: Path = Path(".")) -> CounterSet:
    cfg = yaml.safe_load(Path(root, path).read_text(encoding="utf-8"))
    vocab = Path(root, cfg["vocab_dir"])
    specs = cfg["counters"]
    head = headline or cfg["headline"]
    if head not in specs:
        raise CounterError(f"headline counter {head!r} not in {path}")
    sec = [n for n in cfg.get("secondary", []) if n != head]
    return CounterSet(build_counter(head, specs[head], vocab),
                      [build_counter(n, specs[n], vocab) for n in sec],
                      Path(root, cfg["cache_dir"]))
