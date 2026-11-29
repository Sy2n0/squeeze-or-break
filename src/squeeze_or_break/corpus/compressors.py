"""corpus 모드의 압축 도구 인터페이스.

도구는 샘플 하나를 받아 압축 결과 텍스트를 돌려준다. 붙는 방식(method)
- identity: 압축 없음 (기준선)
- snapshot: 저장된 출력 텍스트를 도구에 넣는다 (텍스트를 받는 도구, 프록시형 도구)
- fixture:  레시피를 도구 이미지 안에서 다시 실행한다 (명령을 직접 실행하는 도구, 예: RTK)

복구 가능 보존율을 위해, 도구는 출력에 남긴 포인터(예: "전체 로그는 X에")로 **측정 시점에 실제로**
되찾을 수 있는 원본 텍스트를 `recovered`로 돌려줄 수 있다. 어떤 도구든 같은 규칙이다:
포인터가 출력에 보여야 하고, 그 포인터로 읽은 내용만 인정한다.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path

from .collect import Sample


@dataclass
class Compressed:
    text: str
    recovered: list[str] = field(default_factory=list)  # 출력의 포인터로 되찾은 원본
    pointers: list[str] = field(default_factory=list)  # 출력에서 찾은 포인터 문자열 (기록용)
    error: str | None = None
    # 픽스처 방식: 같은 픽스처·같은 실행에서 얻은 원본 명령 출력과 그 정답. 있으면 저장된 스냅샷 대신 이것과 비교한다.
    baseline: Sample | None = None


class Compressor(ABC):
    name: str
    method: str  # identity | snapshot | fixture

    @abstractmethod
    def version(self) -> str: ...

    def describe(self) -> dict:
        return {"name": self.name, "method": self.method, "version": self.version()}

    @abstractmethod
    def compress(self, sample: Sample) -> Compressed: ...


class IdentityCompressor(Compressor):
    """압축 없음. 토큰 절감률 0%, 보존율 100%가 나와야 측정기가 맞는 것이다."""

    name = "identity"
    method = "identity"

    def version(self) -> str:
        from .. import __version__

        return f"builtin-{__version__}"

    def compress(self, sample: Sample) -> Compressed:
        return Compressed(sample.output)


class FixtureCompressor(Compressor):
    """명령을 직접 실행하는 도구의 공통 부분. 하위 클래스는 wrap()만 정한다 (예: ["rtk", *cmd]).

    샘플마다 레시피를 다시 실행해 원본 명령 출력(baseline)과 도구 출력을 짝으로 만든다.
    저장된 스냅샷과 비교하지 않는다: 도구가 실행한 그 픽스처의 원본이 비교 기준이다.
    레포는 `sob corpus fetch`로 받아 둔 캐시만 쓴다 (측정 중 네트워크 없음).
    """

    method = "fixture"

    def __init__(self, recipes_dir: Path = Path("corpus/recipes"),
                 repo_cache: Path = Path(".sob/cache/repos")) -> None:
        self.recipes_dir = Path(recipes_dir)
        self.repo_cache = Path(repo_cache)

    @abstractmethod
    def wrap(self, cmd: list[str]) -> list[str]: ...

    def recover(self, text: str) -> tuple[list[str], list[str]]:
        """출력에 남은 포인터로 원본을 되찾는다. (포인터 목록, 되찾은 텍스트 목록). 기본은 없음."""
        return [], []

    def compress(self, sample: Sample) -> Compressed:
        from .collect import Collector, RecipeError, load_recipe

        try:
            recipe = load_recipe(self.recipes_dir / f"{sample.meta['recipe']}.yaml")
            raw, out, code = Collector(recipe).collect_pair(sample.sample_id, self.wrap, self.repo_cache)
        except RecipeError as e:
            return Compressed("", error=f"fixture: {e}")
        pointers, recovered = self.recover(out)
        return Compressed(out, recovered=recovered, pointers=pointers, baseline=raw,
                          error=None if out.strip() else f"empty tool output (exit {code})")


COMPRESSORS: dict[str, type[Compressor]] = {IdentityCompressor.name: IdentityCompressor}


def get_compressor(name: str) -> Compressor:
    try:
        return COMPRESSORS[name]()
    except KeyError:
        raise ValueError(f"unknown compressor {name!r} (available: {sorted(COMPRESSORS)})") from None
