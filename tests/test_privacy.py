"""fail-closed 개인정보 검사와 pre-commit hook.

재발 방지 대상: 식별자 추출이 실패해 빈 패턴으로 검사하면 모든 것이 "통과"하거나 모든 것이 걸리는 사고.
검사할 수 없으면 반드시 오류(종료 코드 2)여야 하고, hook은 커밋을 막아야 한다.
"""

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from squeeze_or_break import privacy
from squeeze_or_break.corpus.verify import verify_corpus
from squeeze_or_break.privacy import Pattern, PrivacyCheckError, machine_patterns, self_test

ROOT = Path(__file__).resolve().parents[1]
OK = dict(user="tester01", host="build-host-7", home=r"C:\Users\tester01")


# --- 빈 패턴 / 추출 실패 → 오류 -------------------------------------------------


@pytest.mark.parametrize("field", ["user", "host", "home"])
@pytest.mark.parametrize("bad", ["", "  ", "ab"])
def test_empty_or_short_identifier_is_an_error_not_a_pass(field, bad):
    with pytest.raises(PrivacyCheckError, match="refusing to report 'clean'"):
        machine_patterns(**{**OK, field: bad})


def test_extraction_exception_is_an_error(monkeypatch):
    def boom():
        raise OSError("no user")

    monkeypatch.setattr(privacy.getpass, "getuser", boom)
    with pytest.raises(PrivacyCheckError):
        machine_patterns(host="build-host-7", home=r"C:\Users\tester01")


def test_empty_pattern_list_fails_self_test():
    with pytest.raises(PrivacyCheckError, match="no privacy patterns"):
        self_test([])


def test_broken_pattern_fails_self_test():
    # 빈 정규식은 모든 줄에 걸리거나(검색) 아무것도 못 잡는 식으로 고장 난다. 어느 쪽이든 오류여야 한다.
    for broken in (Pattern("username", re.compile(""), "by someone"),
                   Pattern("username", re.compile("zzz-never"), "by someone")):
        with pytest.raises(PrivacyCheckError, match="self-test"):
            self_test([broken])


def test_main_exits_2_when_identifiers_unavailable(monkeypatch, capsys):
    monkeypatch.setattr(privacy.getpass, "getuser", lambda: "")
    assert privacy.main(["--all", "--repo", str(ROOT)]) == 2
    assert "ERROR" in capsys.readouterr().err


def test_verify_corpus_fails_closed(tmp_path):
    with pytest.raises(PrivacyCheckError, match="not found"):
        verify_corpus(tmp_path / "missing")
    (tmp_path / "empty").mkdir()
    with pytest.raises(PrivacyCheckError, match="no samples"):
        verify_corpus(tmp_path / "empty")
    with pytest.raises(PrivacyCheckError, match="no privacy patterns"):
        verify_corpus(ROOT / "corpus" / "samples", patterns=[])


def test_cli_verify_exit_2_on_empty_corpus(tmp_path):
    from typer.testing import CliRunner

    from squeeze_or_break.cli import app

    r = CliRunner().invoke(app, ["corpus", "verify", "--root", str(tmp_path)])
    assert r.exit_code == 2


# --- 검출 ------------------------------------------------------------------------


def test_scan_finds_identifiers_without_printing_values():
    pats = machine_patterns(**OK)
    files = [("notes.md", b"built on build-host-7 by TESTER01\n"),
             ("corpus/samples/x/output.txt", "path C:/Users/tester01/x\nmail a.b@c.io\n".encode()),
             ("src/ok.py", b"print('hello')\n")]
    found = privacy.check_files(files, pats, ROOT / "does-not-matter")
    labels = {(f.path, f.label) for f in found}
    assert ("notes.md", "hostname") in labels and ("notes.md", "username") in labels
    assert ("corpus/samples/x/output.txt", "home-path") in labels
    assert ("corpus/samples/x/output.txt", "email") in labels
    assert not any(f.path == "src/ok.py" for f in found)
    assert all("tester01" not in f.label and "build-host" not in f.label for f in found)


def test_repository_is_clean_right_now():
    assert privacy.main(["--all", "--repo", str(ROOT)]) == 0


# --- pre-commit hook 끝까지 ---------------------------------------------------------


def _repo_with_hook(tmp_path: Path) -> Path:
    repo = tmp_path / "r"
    repo.mkdir()
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True, env=env)
    (repo / ".githooks").mkdir()
    shutil.copy(ROOT / ".githooks" / "pre-commit", repo / ".githooks" / "pre-commit")
    subprocess.run(["git", "config", "core.hooksPath", ".githooks"], cwd=repo, check=True, env=env)
    return repo


def _commit(repo: Path, name: str, content: str, **env_overrides) -> subprocess.CompletedProcess:
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1",
               GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@localhost",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@localhost",
               SOB_PYTHON=sys.executable, SOB_PRIVACY_EXTRA="CanaryLeakName")
    env.update(env_overrides)
    env = {k: v for k, v in env.items() if v is not None}
    (repo / name).write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", name], cwd=repo, check=True, env=env)
    return subprocess.run(["git", "commit", "-q", "-m", "x"], cwd=repo, env=env,
                          capture_output=True, text=True)


def test_hook_blocks_leak_and_allows_clean(tmp_path):
    repo = _repo_with_hook(tmp_path)
    leak = _commit(repo, "a.txt", "written by CanaryLeakName\n")
    assert leak.returncode != 0 and "commit blocked" in leak.stderr
    assert "CanaryLeakName" not in leak.stderr  # 값은 출력하지 않는다
    subprocess.run(["git", "reset", "-q"], cwd=repo, check=True)
    clean = _commit(repo, "b.txt", "nothing personal here\n")
    assert clean.returncode == 0, clean.stderr


def test_hook_blocks_when_check_cannot_run(tmp_path):
    repo = _repo_with_hook(tmp_path)
    # 사용자명을 1글자로 만들어 식별자 추출을 실패시킨다 → 오류(2) → 커밋 차단
    short_user = {k: "x" for k in ("LOGNAME", "USER", "LNAME", "USERNAME")}
    r = _commit(repo, "c.txt", "clean\n", **short_user)
    assert r.returncode != 0 and "ERROR" in r.stderr and "commit blocked" in r.stderr


def test_hook_blocks_when_python_is_missing(tmp_path):
    repo = _repo_with_hook(tmp_path)
    r = _commit(repo, "d.txt", "clean\n", SOB_PYTHON=None)  # 임시 레포에는 .venv가 없다
    assert r.returncode != 0 and "no Python venv found" in r.stderr


def test_this_repository_uses_the_hook():
    out = subprocess.run(["git", "config", "core.hooksPath"], cwd=ROOT, capture_output=True, text=True)
    assert out.stdout.strip() == ".githooks", "run: uv run sob privacy install-hook"
