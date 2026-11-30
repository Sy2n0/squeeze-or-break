"""고정 Docker 이미지 정의·빌드·실행 (corpus 수집과 측정이 같이 쓴다).

이미지
- sob-runtime (docker/runtime): 공통 실행 환경. 공개(GHCR) 가능한 유일한 이미지.
- sob-tool-<name> (docker/tools/<name>): runtime 위에 압축 도구를 공식 릴리스에서 sha256 검증 후 설치.
  로컬 전용, 공개하지 않는다.

같은 이미지 판정
- recipe_hash: 이미지 정의 폴더의 모든 파일 내용(+ 부모 이미지의 recipe_hash)의 해시. 태그는 <name>:<hash 16자>.
- 로컬 빌드의 이미지 ID는 빌드 시각 때문에 PC마다 다를 수 있다. 비트 단위로 같은 이미지는
  docker/image.lock.json에 digest가 적힌 공개 이미지를 받아 쓸 때만 보장된다 (첫 공개 이후).

네트워크
- 측정 컨테이너는 항상 --network none. 네트워크는 레포를 받는 수집의 fetch 단계(bridge)에서만 쓴다.
- network 인자는 "none" 또는 "bridge"만 허용하고, 기본값은 "none"이다.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PLATFORM = "linux/amd64"
HOSTNAME = "sob-collector"
CONTAINER_USER = "sobcollector"
CONTAINER_HOME = f"/home/{CONTAINER_USER}"
WORKDIR = "/work"
NETWORKS = ("none", "bridge")
DOCKER_ENV = "SOB_DOCKER"  # docker 실행 파일 경로 (PATH에 없을 때)


class ContainerError(RuntimeError):
    pass


@dataclass(frozen=True)
class ImageSpec:
    name: str
    context: Path  # 저장소 루트 기준 상대 경로
    parent: "ImageSpec | None" = None
    publishable: bool = False


RUNTIME = ImageSpec("sob-runtime", Path("docker/runtime"), publishable=True)
TOOLS = {name: ImageSpec(f"sob-tool-{name}", Path(f"docker/tools/{name}"), parent=RUNTIME)
         for name in ("rtk", "squeez", "headroom")}


def docker_bin() -> str:
    d = os.environ.get(DOCKER_ENV) or shutil.which("docker")
    if not d or not Path(d).exists() and shutil.which(d) is None:
        raise ContainerError("docker not found. Install Docker Desktop (or Docker Engine), or set "
                             f"{DOCKER_ENV} to the docker executable.")
    if os.environ.get(DOCKER_ENV):
        # docker는 같은 폴더의 도우미(docker-credential-desktop 등)를 PATH에서 찾는다. 이 프로세스에만 더한다.
        bindir = str(Path(d).parent)
        if bindir not in os.environ.get("PATH", "").split(os.pathsep):
            os.environ["PATH"] = bindir + os.pathsep + os.environ.get("PATH", "")
    return d


def recipe_hash(spec: ImageSpec, root: Path) -> str:
    h = hashlib.sha256()
    if spec.parent is not None:
        h.update(b"parent\0" + recipe_hash(spec.parent, root).encode())
    ctx = Path(root) / spec.context
    files = sorted(p for p in ctx.rglob("*") if p.is_file())
    if not (ctx / "Dockerfile").is_file():
        raise ContainerError(f"{spec.context}/Dockerfile not found")
    for p in files:
        h.update(p.relative_to(ctx).as_posix().encode() + b"\0")
        h.update(p.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return h.hexdigest()


def local_tag(spec: ImageSpec, root: Path) -> str:
    return f"{spec.name}:{recipe_hash(spec, root)[:16]}"


def base_digest(root: Path) -> str:
    text = (Path(root) / RUNTIME.context / "Dockerfile").read_text(encoding="utf-8")
    m = re.search(r"^FROM\s+(\S+@sha256:[0-9a-f]{64})\s*$", text, re.MULTILINE)
    if not m:
        raise ContainerError("runtime base image must be pinned by digest (FROM name@sha256:...)")
    return m.group(1)


def load_lock(root: Path) -> dict[str, Any]:
    return json.loads((Path(root) / "docker" / "image.lock.json").read_text(encoding="utf-8"))


def _inspect(docker: str, ref: str) -> dict | None:
    p = subprocess.run([docker, "image", "inspect", ref], capture_output=True, text=True)
    if p.returncode != 0:
        return None
    return json.loads(p.stdout)[0]


def build_args(docker: str, spec: ImageSpec, root: Path, parent_ref: str | None = None) -> list[str]:
    args = [docker, "build", "--platform", PLATFORM, "-t", local_tag(spec, root)]
    if parent_ref:
        args += ["--build-arg", f"RUNTIME_IMAGE={parent_ref}"]
    return args + [str(Path(root) / spec.context)]


def runtime_ref(docker: str, root: Path) -> tuple[str, dict]:
    """공개 digest가 lock에 있으면 그것을 받아 쓰고, 없으면 로컬 빌드한다."""
    lock = load_lock(root).get("runtime", {})
    rh = recipe_hash(RUNTIME, root)
    if lock.get("digest"):
        if lock.get("recipe_hash") != rh:
            raise ContainerError("docker/image.lock.json is stale: runtime recipe changed since publish")
        ref = f"{lock['ref']}@{lock['digest']}"
        if _inspect(docker, ref) is None:
            subprocess.run([docker, "pull", "--platform", PLATFORM, ref], check=True)
        return ref, {"published": True, "repo_digest": lock["digest"]}
    tag = local_tag(RUNTIME, root)
    if _inspect(docker, tag) is None:
        subprocess.run(build_args(docker, RUNTIME, root), check=True)
    return tag, {"published": False, "repo_digest": None}


def ensure_image(docker: str, spec: ImageSpec, root: Path) -> tuple[str, dict]:
    if spec is RUNTIME:
        ref, extra = runtime_ref(docker, root)
    else:
        parent_ref, _ = ensure_image(docker, spec.parent, root)  # type: ignore[arg-type]
        ref, extra = local_tag(spec, root), {"published": False, "repo_digest": None}
        if _inspect(docker, ref) is None:
            subprocess.run(build_args(docker, spec, root, parent_ref), check=True)
    info = _inspect(docker, ref) or {}
    return ref, {
        "name": spec.name,
        "ref": ref,
        "id": info.get("Id"),
        "recipe_hash": recipe_hash(spec, root),
        "base_digest": base_digest(root),
        "platform": PLATFORM,
        **extra,
    }


def run_args(
    docker: str,
    image_ref: str,
    root: Path,
    cmd: list[str],
    *,
    image_info: dict,
    network: str = "none",
    env: dict[str, str] | None = None,
    host_is_posix: bool | None = None,
) -> list[str]:
    if network not in NETWORKS:
        raise ContainerError(f"network must be one of {NETWORKS}, got {network!r}")
    posix = (platform.system() != "Windows") if host_is_posix is None else host_is_posix
    args = [
        docker, "run", "--rm", "--platform", PLATFORM, "--hostname", HOSTNAME,
        "--network", network,
        "-v", f"{Path(root).resolve()}:{WORKDIR}", "-w", WORKDIR,
        "-e", f"PYTHONPATH={WORKDIR}/src",
        "-e", f"SOB_NETWORK={network}",
        "-e", "SOB_IMAGE_JSON=" + json.dumps(image_info, sort_keys=True, separators=(",", ":")),
    ]
    for k, v in (env or {}).items():
        args += ["-e", f"{k}={v}"]
    if posix:
        # Linux/macOS 호스트에서 바인드 마운트에 쓰려면 호스트 uid로 돌아야 한다. 이름·홈은 고정한다.
        args += ["--user", f"{os.getuid()}:{os.getgid()}",  # type: ignore[attr-defined]
                 "-e", f"HOME={CONTAINER_HOME}", "-e", f"USER={CONTAINER_USER}",
                 "-e", f"LOGNAME={CONTAINER_USER}"]
    return args + [image_ref, *cmd]


def observed_interfaces() -> list[str] | None:
    """컨테이너 안에서 실제 네트워크 인터페이스 목록 (--network none이면 ['lo']뿐)."""
    p = Path("/sys/class/net")
    return sorted(os.listdir(p)) if p.is_dir() else None


def image_versions() -> dict | None:
    p = Path("/opt/sob/versions.json")
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None
