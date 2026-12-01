"""Definition, build and run of the pinned Docker images (shared by corpus collection and measurement).

Images
- sob-runtime (docker/runtime): the common runtime. The only image that may be published (GHCR).
- sob-tool-<name> (docker/tools/<name>): a compression tool installed on top of the runtime from its official release, sha256-verified.
  Local only, never published.

Same-image check
- recipe_hash: hash of every file in the image definition folder (+ the parent image's recipe_hash). Tag: <name>:<first 16 of hash>.
- Local builds can have different image IDs per machine because of build time. A bit-identical image is guaranteed only
  when pulling the published image whose digest is in docker/image.lock.json (after the first release).

Network
- Measurement containers always use --network none. The network is used only in the fetch step (bridge) that downloads repos.
- The network argument accepts only "none" or "bridge"; the default is "none".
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
DOCKER_ENV = "SOB_DOCKER"  # path to the docker executable (when it is not on PATH)


class ContainerError(RuntimeError):
    pass


@dataclass(frozen=True)
class ImageSpec:
    name: str
    context: Path  # relative to the repository root
    parent: "ImageSpec | None" = None
    publishable: bool = False


RUNTIME = ImageSpec("sob-runtime", Path("docker/runtime"), publishable=True)
TOOLS = {name: ImageSpec(f"sob-tool-{name}", Path(f"docker/tools/{name}"), parent=RUNTIME)
         for name in ("rtk", "squeez", "headroom", "tokenjuice")}


def docker_bin() -> str:
    d = os.environ.get(DOCKER_ENV) or shutil.which("docker")
    if not d or not Path(d).exists() and shutil.which(d) is None:
        raise ContainerError("docker not found. Install Docker Desktop (or Docker Engine), or set "
                             f"{DOCKER_ENV} to the docker executable.")
    if os.environ.get(DOCKER_ENV):
        # docker looks up helpers in the same folder (docker-credential-desktop etc.) on PATH. Add it for this process only.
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
    """Pull the published digest if the lock has one; otherwise build locally."""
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
        # On Linux/macOS hosts, writing to a bind mount requires the host uid. Name and home stay fixed.
        args += ["--user", f"{os.getuid()}:{os.getgid()}",  # type: ignore[attr-defined]
                 "-e", f"HOME={CONTAINER_HOME}", "-e", f"USER={CONTAINER_USER}",
                 "-e", f"LOGNAME={CONTAINER_USER}"]
    return args + [image_ref, *cmd]


def observed_interfaces() -> list[str] | None:
    """Network interfaces actually present in the container (only ['lo'] with --network none)."""
    p = Path("/sys/class/net")
    return sorted(os.listdir(p)) if p.is_dir() else None


def image_versions() -> dict | None:
    p = Path("/opt/sob/versions.json")
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None
