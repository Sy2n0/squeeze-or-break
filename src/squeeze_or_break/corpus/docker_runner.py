"""레시피를 고정 이미지(sob-runtime) 안에서 실행한다. 두 단계로 나눠 네트워크를 fetch에만 준다.

1. fetch  (--network bridge): 공개 레포를 .sob/cache/repos/<recipe>.git 에 bare clone (고정 커밋 확인)
2. collect (--network none): 캐시에서 로컬 clone → 변이 → 명령 실행 → 샘플 저장
   컨테이너 안에서 실제 인터페이스가 lo 뿐인지 확인하고, 아니면 멈춘다 (fail-closed).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from .. import containers as C
from .collect import RecipeError

REPO_CACHE = ".sob/cache/repos"


def _rel(p: Path, root: Path, what: str) -> str:
    try:
        return Path(p).resolve().relative_to(root).as_posix()
    except ValueError:
        raise RecipeError(f"{what} must be inside the repository: {p}") from None


def collect_in_docker(recipes: list[Path], out: Path, samples: list[str] | None,
                      repo_root: Path = Path(".")) -> int:
    try:
        docker = C.docker_bin()
        root = Path(repo_root).resolve()
        ref, info = C.ensure_image(docker, C.RUNTIME, root)
    except C.ContainerError as e:
        raise RecipeError(str(e)) from None
    rel = [_rel(r, root, "recipe") for r in recipes]
    cli = ["python", "-m", "squeeze_or_break.cli", "corpus"]

    fetch = C.run_args(docker, ref, root, [*cli, "fetch", *rel, "--cache", REPO_CACHE],
                       image_info=info, network="bridge")
    code = subprocess.run(fetch).returncode
    if code != 0:
        return code

    collect_cmd = [*cli, "collect", *rel, "--repo-cache", REPO_CACHE, "--out", _rel(out, root, "--out")]
    for s in samples or []:
        collect_cmd += ["--sample", s]
    collect = C.run_args(docker, ref, root, collect_cmd, image_info=info, network="none",
                         env={"SOB_COLLECTOR_RUNTIME": "docker", "SOB_FETCH_NETWORK": "bridge",
                              "SOB_REQUIRE_NO_NETWORK": "1"})
    return subprocess.run(collect).returncode
