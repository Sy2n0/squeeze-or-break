"""고정 이미지와 Docker 수집. Docker 없이 도는 부분(정의·명령 구성)과, Docker가 있으면 도는 통합 테스트."""

import json
import os
import re
import shutil
import tomllib
from pathlib import Path

import pytest

from squeeze_or_break import containers as C
from squeeze_or_break.corpus import RecipeError, load_corpus
from squeeze_or_break.corpus import docker_runner as dr

ROOT = Path(__file__).resolve().parents[1]


# --- 이미지 정의 ---------------------------------------------------------------


def test_base_image_is_pinned_by_digest():
    assert re.fullmatch(r"python:3\.13-bookworm@sha256:[0-9a-f]{64}", C.base_digest(ROOT))


def test_runtime_requirements_are_hash_pinned_and_match_uv_lock():
    reqs = (ROOT / "docker/runtime/requirements.txt").read_text(encoding="utf-8")
    pins = dict(re.findall(r"^([a-z0-9_.-]+)==([^\s;\\]+)", reqs, re.MULTILINE))
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    locked = {p["name"]: p["version"] for p in lock["package"] if "version" in p}
    for name in ("pytest", "pluggy", "typer", "pyyaml", "aiohttp"):
        assert pins[name] == locked[name], name
    blocks = re.split(r"\n(?=[a-z0-9_.-]+==)", reqs.split("\n", 2)[2])
    assert all("--hash=sha256:" in b for b in blocks if "==" in b)


def test_rtk_layer_pins_version_and_official_sha256():
    df = (ROOT / "docker/tools/rtk/Dockerfile").read_text(encoding="utf-8")
    assert "ARG RTK_VERSION=v1.2.1" in df
    assert "ARG RTK_ASSET=rtk-x86_64-unknown-linux-musl.tar.gz" in df  # 공식 기본 에디션(rtk, oss 아님)
    assert re.search(r"ARG RTK_SHA256=[0-9a-f]{64}\n", df)
    assert "sha256sum -c -" in df
    assert "/opt/sob/licenses/rtk/" in df  # BUSL: 라이선스를 사본과 함께 표시
    assert "releases/download/${RTK_VERSION}/${RTK_ASSET}" in df


def test_only_runtime_is_publishable():
    assert C.RUNTIME.publishable is True
    assert all(not t.publishable for t in C.TOOLS.values())
    lock = C.load_lock(ROOT)
    assert set(lock) - {"_comment"} == {"runtime"}  # 도구 이미지는 lock(공개 목록)에 없다


def test_recipe_hash_is_content_addressed_and_chains_parent(tmp_path):
    a = C.recipe_hash(C.RUNTIME, ROOT)
    assert a == C.recipe_hash(C.RUNTIME, ROOT) and len(a) == 64
    assert C.local_tag(C.TOOLS["rtk"], ROOT).startswith("sob-tool-rtk:")
    # 부모(runtime) 정의가 바뀌면 도구 이미지의 해시도 바뀐다
    fake = tmp_path / "repo"
    shutil.copytree(ROOT / "docker", fake / "docker")
    before = C.recipe_hash(C.TOOLS["rtk"], fake)
    (fake / "docker/runtime/write_versions.py").write_text("# changed\n", encoding="utf-8")
    assert C.recipe_hash(C.TOOLS["rtk"], fake) != before


def test_stale_lock_is_refused(tmp_path):
    fake = tmp_path / "repo"
    shutil.copytree(ROOT / "docker", fake / "docker")
    (fake / "docker/image.lock.json").write_text(json.dumps(
        {"runtime": {"ref": "ghcr.io/x/sob-runtime", "digest": "sha256:" + "0" * 64,
                     "recipe_hash": "not-the-current-hash"}}), encoding="utf-8")
    with pytest.raises(C.ContainerError, match="stale"):
        C.runtime_ref("docker", fake)


# --- 실행 명령 ------------------------------------------------------------------


def info():
    return {"name": "sob-runtime", "ref": "sob-runtime:abc", "recipe_hash": "x"}


@pytest.mark.parametrize("posix", [True, False])
def test_run_args_fixed_and_no_host_env(posix, monkeypatch):
    if not hasattr(os, "getuid"):
        monkeypatch.setattr(C.os, "getuid", lambda: 1000, raising=False)
        monkeypatch.setattr(C.os, "getgid", lambda: 1000, raising=False)
    args = C.run_args("docker", "sob-runtime:abc", ROOT, ["python", "-V"], image_info=info(),
                      host_is_posix=posix)
    joined = " ".join(args)
    assert "--platform linux/amd64" in joined and "--hostname sob-collector" in joined
    assert "--network none" in joined  # 기본값은 네트워크 차단
    names = {args[i + 1].split("=", 1)[0] for i, a in enumerate(args) if a == "-e"}
    assert names <= {"PYTHONPATH", "SOB_NETWORK", "SOB_IMAGE_JSON", "HOME", "USER", "LOGNAME"}
    assert ("--user" in args) == posix
    assert args[-3:] == ["sob-runtime:abc", "python", "-V"]


def test_network_must_be_explicit_none_or_bridge():
    with pytest.raises(C.ContainerError, match="network"):
        C.run_args("docker", "img", ROOT, ["true"], image_info=info(), network="host")


def test_collect_in_docker_uses_network_only_for_fetch(monkeypatch):
    calls = []
    monkeypatch.setattr(C, "docker_bin", lambda: "docker")
    monkeypatch.setattr(C, "ensure_image", lambda d, spec, root: ("sob-runtime:abc", info()))
    monkeypatch.setattr(dr.subprocess, "run", lambda args: calls.append(args) or type("R", (), {"returncode": 0})())
    assert dr.collect_in_docker([ROOT / "corpus/recipes/tomli.yaml"], ROOT / "corpus/samples", None,
                                repo_root=ROOT) == 0
    fetch, collect = calls
    net = lambda a: a[a.index("--network") + 1]  # noqa: E731
    assert net(fetch) == "bridge" and "fetch" in fetch
    assert net(collect) == "none" and "collect" in collect
    assert "SOB_REQUIRE_NO_NETWORK=1" in collect and "SOB_FETCH_NETWORK=bridge" in collect
    assert "--repo-cache" in collect


def test_missing_docker_is_a_clear_error(monkeypatch):
    monkeypatch.delenv(C.DOCKER_ENV, raising=False)
    monkeypatch.setattr(C.shutil, "which", lambda name: None)
    with pytest.raises(C.ContainerError, match="Install Docker"):
        C.docker_bin()
    with pytest.raises(RecipeError, match="docker not found"):
        dr.collect_in_docker([ROOT / "corpus/recipes/tomli.yaml"], ROOT / "corpus/samples", None, ROOT)


def test_require_no_network_is_fail_closed(monkeypatch):
    from squeeze_or_break.corpus import Collector, load_recipe

    monkeypatch.setenv("SOB_REQUIRE_NO_NETWORK", "1")
    monkeypatch.setattr(C, "observed_interfaces", lambda: ["eth0", "lo"])
    with pytest.raises(RecipeError, match="network is not disabled"):
        Collector(load_recipe(ROOT / "corpus/recipes/tomli.yaml")).collect()
    monkeypatch.setattr(C, "observed_interfaces", lambda: None)  # 확인할 수 없어도 오류
    with pytest.raises(RecipeError, match="network is not disabled"):
        Collector(load_recipe(ROOT / "corpus/recipes/tomli.yaml")).collect()


# --- 공식 corpus는 Linux/docker 하나 -------------------------------------------------


def test_official_corpus_is_linux_docker_only():
    for s in load_corpus(ROOT / "corpus/samples"):
        c, img, net = s.meta["collector"], s.meta["image"], s.meta["network"]
        assert (c["platform"], c["runtime"]) == ("Linux", "docker"), s.sample_id
        assert s.meta["recollect_pending"] is None
        assert img["name"] == "sob-runtime" and img["platform"] == "linux/amd64"
        assert img["base_digest"] == C.base_digest(ROOT)
        assert len(img["recipe_hash"]) == 64
        assert net == {"fetch": "bridge", "collect": "none", "collect_interfaces": ["lo"]}
        tools = s.meta["tools"]
        assert tools["python"].startswith("3.13.") and tools["git"].startswith("git version")
        assert tools["os"]["version_id"] == "12"


# --- Docker가 있으면 실제로 -----------------------------------------------------------

needs_docker = pytest.mark.skipif(
    not (os.environ.get(C.DOCKER_ENV) or shutil.which("docker")), reason="docker not available")


@needs_docker
def test_rtk_image_has_pinned_rtk_and_no_network():
    import subprocess

    docker = C.docker_bin()
    ref, img = C.ensure_image(docker, C.TOOLS["rtk"], ROOT)
    out = subprocess.run(
        C.run_args(docker, ref, ROOT, ["sh", "-c", "cat /opt/sob/versions.json; ls /sys/class/net"],
                   image_info=img, host_is_posix=False),
        capture_output=True, text=True, check=True).stdout
    versions = json.loads(out[: out.rindex("}") + 1])
    assert versions["tools"]["rtk"] == "rtk 1.2.1"
    assert out.strip().splitlines()[-1] == "lo"


@needs_docker
def test_collect_in_docker_end_to_end():
    out = ROOT / ".sob" / "test-docker-samples"
    shutil.rmtree(out, ignore_errors=True)
    try:
        assert dr.collect_in_docker([ROOT / "corpus/recipes/tomli.yaml"], out,
                                    ["tomli-git-show-tomllib-compat"], repo_root=ROOT) == 0
        [s] = load_corpus(out)
        assert s.meta["network"]["collect_interfaces"] == ["lo"]
        official = (ROOT / "corpus/samples/tomli-git-show-tomllib-compat/output.txt").read_text("utf-8")
        assert s.output == official  # 같은 이미지·레시피면 같은 출력
    finally:
        shutil.rmtree(out, ignore_errors=True)
