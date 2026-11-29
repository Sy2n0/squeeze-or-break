"""Docker 수집 실행 방식. Docker가 없어도 도는 부분(명령 구성, 고정 여부)과, 있으면 도는 통합 테스트."""

import re
import shutil
import tomllib
from pathlib import Path

import pytest

from squeeze_or_break.corpus import RecipeError
from squeeze_or_break.corpus import docker_runner as dr

ROOT = Path(__file__).resolve().parents[1]
DOCKER_DIR = ROOT / "corpus" / "docker"


def test_base_image_is_pinned_by_digest():
    ref = dr.base_image(DOCKER_DIR)
    assert ref.startswith("python:3.13-bookworm@sha256:")
    assert re.fullmatch(r"python:3\.13-bookworm@sha256:[0-9a-f]{64}", ref)


def test_requirements_are_hash_pinned_and_match_uv_lock():
    reqs = (DOCKER_DIR / "requirements.txt").read_text(encoding="utf-8")
    pins = dict(re.findall(r"^([a-z0-9_.-]+)==([^\s;\\]+)", reqs, re.MULTILINE))
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    locked = {p["name"]: p["version"] for p in lock["package"] if "version" in p}
    for name in ("pytest", "pluggy", "typer", "pyyaml", "aiohttp"):
        assert pins[name] == locked[name], name
    # 모든 패키지에 해시가 있다 (--require-hashes)
    blocks = re.split(r"\n(?=[a-z0-9_.-]+==)", reqs.split("\n", 2)[2])
    assert all("--hash=sha256:" in b for b in blocks if "==" in b)


def test_image_tag_is_content_addressed():
    assert dr.image_tag(DOCKER_DIR) == dr.image_tag(DOCKER_DIR)
    assert re.fullmatch(r"sob-corpus:[0-9a-f]{16}", dr.image_tag(DOCKER_DIR))


@pytest.mark.parametrize("posix", [True, False])
def test_run_args_are_fixed_and_pass_no_host_env(posix, monkeypatch):
    if posix and not hasattr(__import__("os"), "getuid"):
        monkeypatch.setattr(dr.os, "getuid", lambda: 1000, raising=False)
        monkeypatch.setattr(dr.os, "getgid", lambda: 1000, raising=False)
    args = dr.run_args("docker", "sob-corpus:abc", ROOT, ["corpus/recipes/tomli.yaml", "--out",
                                                         "corpus/samples"], host_is_posix=posix)
    joined = " ".join(args)
    assert args[:3] == ["docker", "run", "--rm"]
    assert "--platform linux/amd64" in joined and "--hostname sob-collector" in joined
    assert f"{ROOT.resolve()}:/work" in joined
    envs = [args[i + 1] for i, a in enumerate(args) if a == "-e"]
    names = {e.split("=", 1)[0] for e in envs}
    allowed = {"PYTHONPATH", "SOB_COLLECTOR_RUNTIME", "SOB_COLLECTOR_IMAGE", "SOB_COLLECTOR_IMAGE_TAG",
               "HOME", "USER", "LOGNAME"}
    assert names <= allowed, names - allowed
    assert "SOB_COLLECTOR_RUNTIME=docker" in envs
    assert ("--user" in args) == posix
    tail = args[args.index("sob-corpus:abc") + 1:]
    assert tail == ["python", "-m", "squeeze_or_break.cli", "corpus", "collect",
                    "corpus/recipes/tomli.yaml", "--out", "corpus/samples"]


def test_missing_docker_is_a_clear_error(monkeypatch):
    monkeypatch.setattr(dr.shutil, "which", lambda name: None)
    with pytest.raises(RecipeError, match="Install Docker"):
        dr.docker_bin()


def test_cli_docker_flag_without_docker_exits_2(monkeypatch):
    from typer.testing import CliRunner

    from squeeze_or_break.cli import app

    monkeypatch.setattr(dr.shutil, "which", lambda name: None)
    r = CliRunner().invoke(app, ["corpus", "collect", "--docker", "corpus/recipes/tomli.yaml"])
    assert r.exit_code == 2 and "docker not found" in r.output


def test_windows_samples_are_marked_for_recollection():
    from squeeze_or_break.corpus import load_corpus

    for s in load_corpus(ROOT / "corpus" / "samples"):
        c = s.meta["collector"]
        linux_docker = c["platform"] == "Linux" and c.get("runtime") == "docker"
        assert s.meta.get("recollect_pending") == (None if linux_docker else "docker-linux")


needs_docker = pytest.mark.skipif(shutil.which("docker") is None, reason="docker not installed")


@needs_docker
def test_collect_in_docker_produces_linux_samples(tmp_path):
    out = ROOT / "results" / "_docker-test-samples"
    shutil.rmtree(out, ignore_errors=True)
    try:
        code = dr.collect_in_docker([ROOT / "corpus/recipes/tomli.yaml"], out,
                                    ["tomli-git-show-tomllib-compat"], repo_root=ROOT)
        assert code == 0
        from squeeze_or_break.corpus import load_corpus
        from squeeze_or_break.corpus.verify import problems

        [s] = load_corpus(out)
        c = s.meta["collector"]
        assert (c["platform"], c["runtime"]) == ("Linux", "docker")
        assert c["image"] == dr.base_image(DOCKER_DIR)
        assert s.meta["recollect_pending"] is None
        assert problems(s) == []
    finally:
        shutil.rmtree(out, ignore_errors=True)
