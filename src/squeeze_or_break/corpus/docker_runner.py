"""레시피를 고정 Docker 이미지(Linux) 안에서 실행한다.

목적: corpus를 한 플랫폼(Linux)으로 통일하고, 어느 PC에서든 같은 도구 버전으로 수집하기.
- 이미지: corpus/docker/Dockerfile (베이스 digest 고정, 의존성은 uv.lock 해시 고정)
- 이미지 태그는 Dockerfile + requirements.txt 내용의 해시로 정한다 (내용이 같으면 같은 태그)
- --platform linux/amd64 고정 (Apple Silicon에서도 같은 아키텍처로)
- 호스트 환경변수는 넘기지 않는다. 컨테이너에 주는 값은 아래 run_args에 있는 것뿐이다.
"""

from __future__ import annotations

import hashlib
import os
import platform
import re
import shutil
import subprocess
from pathlib import Path

from .collect import RecipeError

DOCKER_DIR = Path("corpus/docker")
PLATFORM = "linux/amd64"
HOSTNAME = "sob-collector"
CONTAINER_USER = "sobcollector"
CONTAINER_HOME = f"/home/{CONTAINER_USER}"
WORKDIR = "/work"


def docker_bin() -> str:
    d = shutil.which("docker")
    if d is None:
        raise RecipeError("docker not found. Install Docker Desktop (or Docker Engine) and retry.")
    return d


def base_image(docker_dir: Path = DOCKER_DIR) -> str:
    text = (docker_dir / "Dockerfile").read_text(encoding="utf-8")
    m = re.search(r"^FROM\s+(\S+@sha256:[0-9a-f]{64})\s*$", text, re.MULTILINE)
    if not m:
        raise RecipeError("Dockerfile base image must be pinned by digest (FROM name@sha256:...)")
    return m.group(1)


def image_tag(docker_dir: Path = DOCKER_DIR) -> str:
    h = hashlib.sha256()
    for name in ("Dockerfile", "requirements.txt"):
        h.update(name.encode() + b"\0" + (docker_dir / name).read_bytes().replace(b"\r\n", b"\n"))
    return f"sob-corpus:{h.hexdigest()[:16]}"


def build_args(docker: str, tag: str, docker_dir: Path = DOCKER_DIR) -> list[str]:
    return [docker, "build", "--platform", PLATFORM, "-t", tag, str(docker_dir)]


def run_args(
    docker: str,
    tag: str,
    repo_root: Path,
    collect_args: list[str],
    *,
    host_is_posix: bool | None = None,
) -> list[str]:
    posix = (platform.system() != "Windows") if host_is_posix is None else host_is_posix
    args = [
        docker, "run", "--rm", "--platform", PLATFORM, "--hostname", HOSTNAME,
        "-v", f"{Path(repo_root).resolve()}:{WORKDIR}", "-w", WORKDIR,
        "-e", f"PYTHONPATH={WORKDIR}/src",
        "-e", "SOB_COLLECTOR_RUNTIME=docker",
        "-e", f"SOB_COLLECTOR_IMAGE={base_image(Path(repo_root) / DOCKER_DIR)}",
        "-e", f"SOB_COLLECTOR_IMAGE_TAG={tag}",
    ]
    if posix:
        # Linux/macOS 호스트에서는 바인드 마운트에 쓰려면 호스트 uid로 돌아야 한다.
        # 이름·홈은 그대로 고정해서 자리표시자 치환이 바뀌지 않게 한다.
        args += ["--user", f"{os.getuid()}:{os.getgid()}",  # type: ignore[attr-defined]
                 "-e", f"HOME={CONTAINER_HOME}", "-e", f"USER={CONTAINER_USER}",
                 "-e", f"LOGNAME={CONTAINER_USER}"]
    return args + [tag, "python", "-m", "squeeze_or_break.cli", "corpus", "collect", *collect_args]


def ensure_image(docker: str, tag: str, docker_dir: Path = DOCKER_DIR) -> None:
    probe = subprocess.run([docker, "image", "inspect", tag], capture_output=True)
    if probe.returncode != 0:
        subprocess.run(build_args(docker, tag, docker_dir), check=True)


def collect_in_docker(recipes: list[Path], out: Path, samples: list[str] | None,
                      repo_root: Path = Path(".")) -> int:
    docker = docker_bin()
    docker_dir = Path(repo_root) / DOCKER_DIR
    tag = image_tag(docker_dir)
    ensure_image(docker, tag, docker_dir)
    root = Path(repo_root).resolve()
    rel = []
    for r in recipes:
        try:
            rel.append(Path(r).resolve().relative_to(root).as_posix())
        except ValueError:
            raise RecipeError(f"recipe must be inside the repository: {r}") from None
    try:
        out_rel = Path(out).resolve().relative_to(root).as_posix()
    except ValueError:
        raise RecipeError(f"--out must be inside the repository: {out}") from None
    collect_args = [*rel, "--out", out_rel]
    for s in samples or []:
        collect_args += ["--sample", s]
    return subprocess.run(run_args(docker, tag, root, collect_args)).returncode
