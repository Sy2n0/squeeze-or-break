"""교체 가능한 토큰 카운터와 카운터별 캐시.

카운터 종류 (kind)
- exact:    바이트 수처럼 정의상 정확한 값
- approx:   Claude 토크나이저가 아닌 근사치 (tiktoken o200k_base)
- estimate: Anthropic 토큰 카운팅 API 값 (문서상 "estimate")

카운터 id에는 버전·모델이 들어간다 (예: tiktoken-o200k_base@0.14.0). 캐시 파일은 id마다 따로라서
토크나이저나 모델이 바뀌어도 이전 값과 섞이지 않는다.

오프라인 원칙: tiktoken 어휘 파일은 `sob tokens fetch`로만 받는다. 셀 때 파일이 없거나 해시가 다르면
몰래 내려받지 않고 오류로 멈춘다 (fail-closed).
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
    name: str  # 설정 이름 (예: tiktoken-o200k_base)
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
    cacheable = False  # 계산이 자명하다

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
        """어휘 파일을 받는다 (네트워크가 필요한 유일한 단계). sha256이 다르면 저장하지 않는다."""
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
            # 공식 정의(정규식·특수 토큰)는 그대로 쓰고, 어휘 파일 위치만 로컬 캐시로 바꾼다.
            if blobpath != self.url or (expected_hash and expected_hash != self.sha256):
                raise CounterError(f"tiktoken asked for {blobpath}; config pins {self.url}")
            return real_loader(str(p), expected_hash=expected_hash)

        openai_public.load_tiktoken_bpe = local_loader
        # 로컬 파일을 읽으므로 tiktoken 자체 캐시는 쓰지 않는다 (빈 값이면 캐시를 끈다). 환경의 TIKTOKEN_CACHE_DIR
        # (예: 도구 이미지가 도구용으로 둔 읽기 전용 폴더)에 쓰려다 실패하지 않게.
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
        # 샘플은 명령 출력 텍스트다. 특수 토큰 문자열이 들어 있어도 평범한 텍스트로 센다.
        return len(self._encoding().encode(text, disallowed_special=()))


class AnthropicCounter(Counter):
    """Anthropic 토큰 카운팅 API. 메시지 형식으로만 셀 수 있으므로 형식 자체의 토큰을 뺀다.

    count(text) = count_tokens([user: text]) - overhead
    overhead    = count_tokens([user: "."]) - 1   ("." 한 글자를 1토큰으로 보고 형식 몫을 구한다)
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
    """카운터 하나의 캐시: <cache_dir>/<counter id>.jsonl, 한 줄에 {sha256, count}."""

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
        # 다른 측정(다른 도구 이미지)이 같은 캐시를 동시에 쓸 수 있다. 디스크의 최신 내용과 합친 뒤 통째로 바꾼다.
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
