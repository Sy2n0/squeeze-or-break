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
    command: str | None = None  # 도구가 실제로 실행한 명령 (픽스처 방식, 기록용)


class Compressor(ABC):
    name: str
    method: str  # identity | snapshot | fixture
    image: str | None = None  # 측정 이미지 (containers.TOOLS의 키). None이면 sob-runtime
    notes: str = ""  # 리포트 각주에 그대로 실린다 (도구의 알려진 특성)

    @abstractmethod
    def version(self) -> str: ...

    def describe(self) -> dict:
        return {"name": self.name, "method": self.method, "version": self.version(), "image": self.image,
                "notes": self.notes}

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
    """명령을 직접 실행하는 도구의 공통 부분. 하위 클래스는 wrap()을 정한다 (예: ["rtk", *cmd]).

    샘플마다 레시피를 다시 실행해 원본 명령 출력(baseline)과 도구 출력을 짝으로 만든다.
    저장된 스냅샷과 비교하지 않는다: 도구가 실행한 그 픽스처의 원본이 비교 기준이다.
    레포는 `sob corpus fetch`로 받아 둔 캐시만 쓴다 (측정 중 네트워크 없음).

    도구 상태(설정·기록·복구 저장소)는 압축 한 번마다 새 임시 폴더(state)에 둔다. HOME과 XDG 폴더를
    그곳으로 돌려, 이전 실행의 상태가 다음 실행의 출력에 섞이지 않게 한다. 복구(recover)도 같은 state에서 한다.
    """

    method = "fixture"

    def __init__(self, recipes_dir: Path = Path("corpus/recipes"),
                 repo_cache: Path = Path(".sob/cache/repos")) -> None:
        self.recipes_dir = Path(recipes_dir)
        self.repo_cache = Path(repo_cache)
        self.last_command: str | None = None  # 실제로 실행한 도구 명령 (기록용)

    @abstractmethod
    def wrap(self, cmd: list[str], env: dict[str, str]) -> list[str]:
        """에이전트가 친 명령(cmd)을 도구가 실제로 실행하는 명령으로. env는 도구 실행 환경."""

    def tool_env(self, state: Path) -> dict[str, str]:
        """도구 실행에만 더하는 환경변수. 기본: 도구 상태를 state 폴더로."""
        return {"HOME": str(state), "XDG_CONFIG_HOME": str(state / ".config"),
                "XDG_DATA_HOME": str(state / ".local/share"), "XDG_CACHE_HOME": str(state / ".cache"),
                "XDG_STATE_HOME": str(state / ".local/state")}

    def recover(self, text: str, env: dict[str, str], cwd: Path) -> tuple[list[str], list[str]]:
        """출력에 남은 포인터로 원본을 되찾는다. (포인터 목록, 되찾은 텍스트 목록). 기본은 없음.
        픽스처가 남아 있는 동안(같은 state·같은 작업 폴더) 불린다. text는 치환 전 도구 출력이다."""
        return [], []

    def compress(self, sample: Sample) -> Compressed:
        import shutil
        import tempfile

        from .collect import Collector, RecipeError, load_recipe

        state = Path(tempfile.mkdtemp(prefix=f"sob-{self.name}-state-"))
        try:
            env = self.tool_env(state)
            recipe = load_recipe(self.recipes_dir / f"{sample.meta['recipe']}.yaml")
            collector = Collector(recipe)
            raw, out, code = collector.collect_pair(sample.sample_id, self.wrap, self.repo_cache, tool_env=env,
                                                    recover=self.recover)
            pointers, recovered = collector.recovered
        except RecipeError as e:
            return Compressed("", error=f"fixture: {e}")
        finally:
            shutil.rmtree(state, ignore_errors=True)
        return Compressed(out, recovered=recovered, pointers=pointers, baseline=raw, command=self.last_command,
                          error=None if out.strip() else f"empty tool output (exit {code})")


def _run_text(args: list[str], env: dict[str, str] | None = None,
              cwd: Path | None = None) -> "subprocess.CompletedProcess[str]":
    import subprocess

    return subprocess.run(args, env=env, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=300)


class RtkCompressor(FixtureCompressor):
    """RTK (https://github.com/rtk-ai/rtk). 이미지: docker/tools/rtk (v1.2.1, 기본 에디션).

    hook과 같은 방식: Claude Code hook(hooks/claude/rtk-rewrite.sh)은 에이전트의 명령을 `rtk rewrite`에
    넘기고, 바뀐 명령이 나오면(종료 코드 0 또는 3) 그것을 실행하고, 1이면 원래 명령을 그대로 실행한다.
    여기서도 똑같이 한다. 설정은 공식 기본값 그대로다 (config 파일을 만들지 않는다).
    텔레메트리는 기본으로 꺼져 있고(동의 전에는 보내지 않음) RTK_TELEMETRY_DISABLED=1로 한 번 더 끈다.
    측정 컨테이너는 --network none이다.

    복구: 출력에 남은 복구 힌트의 해시로 `rtk recall <hash> --full`을 실행해 되찾은 내용만 인정한다.
    """

    name = "rtk"
    image = "rtk"
    notes = ("`rtk git log` prints relative dates (\"4 weeks ago\"), so its output depends on the day it runs; "
             "repeats on the same day agree, a later rerun may not. `rtk pytest` runs pytest with its own options "
             "(not the recipe's `-v`), and `rtk recall` returns that run's output, so `-v` test ids are not "
             "recoverable. `rtk lint` lists rules with equal counts in a varying order, which the determinism "
             "check reports.")

    def version(self) -> str:
        p = _run_text(["rtk", "--version"])
        return p.stdout.strip() or "unknown"

    def tool_env(self, state: Path) -> dict[str, str]:
        return {**super().tool_env(state), "RTK_TELEMETRY_DISABLED": "1"}

    def wrap(self, cmd: list[str], env: dict[str, str]) -> list[str]:
        import shlex

        typed = shlex.join(cmd)
        p = _run_text(["rtk", "rewrite", typed], env)
        if p.returncode in (0, 3) and p.stdout.strip():
            self.last_command = p.stdout.strip()
            return ["sh", "-c", self.last_command]
        if p.returncode == 1:  # RTK에 해당 필터 없음: hook은 원래 명령을 그대로 실행한다
            self.last_command = f"(passthrough) {typed}"
            return cmd
        raise RuntimeError(f"rtk rewrite exit {p.returncode}: {p.stdout.strip()} {p.stderr.strip()}")

    def recover(self, text: str, env: dict[str, str], cwd: Path) -> tuple[list[str], list[str]]:
        import re

        hashes = list(dict.fromkeys(re.findall(r"rtk recall ([0-9a-f]{6,64})", text)))
        recovered = []
        for h in hashes:
            p = _run_text(["rtk", "recall", h, "--full"], env, cwd)
            if p.returncode == 0 and p.stdout.strip():
                recovered.append(p.stdout)
        return [f"rtk recall {h}" for h in hashes], recovered


class SqueezCompressor(FixtureCompressor):
    """squeez (https://github.com/claudioemmanuel/squeez, Apache-2.0). 이미지: docker/tools/squeez (v1.50.0).

    hook과 같은 방식: Claude Code PreToolUse hook(hooks/pretooluse.sh)은 `squeez hook pre-tool-use`에 hook
    JSON을 넘기고, 돌아온 `updatedInput.command`(= `squeez wrap --session <id> '<cmd>'`)를 실행한다. 여기서도
    같은 JSON을 넣어 hook이 만든 명령을 그대로 실행한다. 출력이 없으면(안전 검사에서 빠진 명령) 원래 명령을 실행한다.
    설정은 공식 기본값 그대로다. 상태(~/.claude/squeez)는 압축 한 번마다 새 폴더라 세션 간 기억(중복 제거 등)은
    측정하지 않는다: 명령 하나의 출력만 잰다.

    복구: 출력의 `[squeez: ... key="<id>" ...]` 표시마다 squeez MCP 서버(`squeez mcp`)의 `squeez_retrieve`를
    실제로 호출해 되찾은 내용만 인정한다.
    """

    name = "squeez"
    image = "squeez"
    session = "sob-measure"
    notes = ("measured one command at a time with a fresh state directory, so squeez's cross-call memory "
             "(deduplicating repeated output across a session) is not exercised.")

    def version(self) -> str:
        p = _run_text(["squeez", "--version"])
        return p.stdout.strip() or "unknown"

    def wrap(self, cmd: list[str], env: dict[str, str]) -> list[str]:
        import json
        import shlex
        import subprocess

        typed = shlex.join(cmd)
        payload = {"session_id": self.session, "hook_event_name": "PreToolUse", "tool_name": "Bash",
                   "tool_input": {"command": typed}}
        p = subprocess.run(["squeez", "hook", "pre-tool-use"], input=json.dumps(payload), env=env,
                           capture_output=True, text=True, encoding="utf-8", timeout=120)
        new = None
        if p.stdout.strip():
            out = json.loads(p.stdout)
            new = out.get("hookSpecificOutput", {}).get("updatedInput", {}).get("command")
        if not new:
            self.last_command = f"(passthrough) {typed}"
            return cmd
        self.last_command = new
        return ["sh", "-c", new]

    def recover(self, text: str, env: dict[str, str], cwd: Path) -> tuple[list[str], list[str]]:
        import json
        import re
        import subprocess

        keys = list(dict.fromkeys(re.findall(r'squeez_retrieve with key="([0-9a-f]{8,64})"', text)))
        if not keys:
            return [], []
        reqs = [{"jsonrpc": "2.0", "id": 0, "method": "initialize",
                 "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                            "clientInfo": {"name": "sob", "version": "0"}}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"}]
        reqs += [{"jsonrpc": "2.0", "id": i + 1, "method": "tools/call",
                  "params": {"name": "squeez_retrieve", "arguments": {"key": k}}} for i, k in enumerate(keys)]
        p = subprocess.run(["squeez", "mcp"], input="".join(json.dumps(r) + "\n" for r in reqs), env=env, cwd=cwd,
                           capture_output=True, text=True, encoding="utf-8", timeout=120)
        recovered = []
        for line in p.stdout.splitlines():
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if isinstance(msg.get("id"), int) and msg["id"] >= 1 and not msg.get("result", {}).get("isError"):
                recovered += [c.get("text", "") for c in msg.get("result", {}).get("content", [])
                              if c.get("type") == "text"]
        return [f'squeez_retrieve key="{k}"' for k in keys], [r for r in recovered if r.strip()]


COMPRESSORS: dict[str, type[Compressor]] = {c.name: c for c in (IdentityCompressor, RtkCompressor,
                                                                 SqueezCompressor)}

# 프록시형 도구는 별도 모듈에서 정의하고 스스로 COMPRESSORS에 등록한다 (어느 쪽을 먼저 불러도 되도록 모듈만 불러온다)
from . import headroom_proxy  # noqa: E402,F401


def __getattr__(name: str):
    if name == "HeadroomCompressor":
        return headroom_proxy.HeadroomCompressor
    raise AttributeError(name)


def get_compressor(name: str) -> Compressor:
    try:
        return COMPRESSORS[name]()
    except KeyError:
        raise ValueError(f"unknown compressor {name!r} (available: {sorted(COMPRESSORS)})") from None
