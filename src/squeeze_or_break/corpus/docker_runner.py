"""Run recipes inside the pinned image (sob-runtime). Split into two steps so only fetch gets the network.

1. fetch  (--network bridge): bare clone of the public repo into .sob/cache/repos/<recipe>.git (pinned commit checked)
2. collect (--network none): local clone from the cache -> mutation -> run the command -> save the sample
   Inside the container, check that the only interface is lo; stop otherwise (fail-closed).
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
