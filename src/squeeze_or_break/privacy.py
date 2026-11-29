"""커밋 전 개인정보 검사 (fail-closed).

원칙: 검사할 수 없으면 통과가 아니라 오류다.
- 사용자명·호스트명·홈 경로를 못 얻거나 너무 짧으면(→ 빈 패턴) 오류(종료 코드 2)로 멈춘다.
- 패턴을 만든 뒤, 각 패턴이 자기 식별자를 넣은 카나리 문장을 실제로 잡는지 먼저 확인한다.
  못 잡으면 검사기가 고장 난 것이므로 오류로 멈춘다.
- 찾은 값은 출력하지 않는다 (파일·줄 번호와 종류만).

검사 범위
- 스테이징된 모든 텍스트 파일: 이 PC의 사용자명, 호스트명, 홈 경로
- corpus/ 아래 파일: 위 + 이메일 형태 문자열 + corpus 불변 조건(verify)

종료 코드: 0 깨끗함, 1 발견, 2 검사 불가(오류). git pre-commit hook(.githooks/pre-commit)은 0이 아니면 커밋을 막는다.
"""

from __future__ import annotations

import argparse
import getpass
import os
import re
import socket
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from .corpus.scrub import EMAIL_RE, _path_variants

MIN_IDENTIFIER_LEN = 3
EXTRA_ENV = "SOB_PRIVACY_EXTRA"  # 쉼표로 구분한 추가 식별자 (더하기만 가능, 빼기 불가)
CORPUS_PREFIX = "corpus/"


class PrivacyCheckError(RuntimeError):
    """검사를 할 수 없는 상태. 통과로 취급하지 않는다."""


@dataclass(frozen=True)
class Pattern:
    label: str  # 출력용 종류 이름 (값은 출력하지 않는다)
    regex: re.Pattern
    canary: str  # 이 패턴이 반드시 잡아야 하는 문장


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    label: str


def _word_pattern(word: str) -> re.Pattern:
    return re.compile(rf"(?<![\w.-]){re.escape(word)}(?![\w-])", re.IGNORECASE)


def _require(value: str, what: str) -> str:
    value = (value or "").strip()
    if len(value) < MIN_IDENTIFIER_LEN:
        raise PrivacyCheckError(
            f"could not determine {what} (empty or shorter than {MIN_IDENTIFIER_LEN} chars); "
            "refusing to report 'clean'"
        )
    return value


def machine_patterns(
    *,
    user: str | None = None,
    host: str | None = None,
    home: str | None = None,
    extra: list[str] | None = None,
) -> list[Pattern]:
    """이 PC를 식별하는 값으로 패턴을 만든다. 어느 하나라도 못 얻으면 PrivacyCheckError."""
    user = _require(user if user is not None else _safe(getpass.getuser), "user name")
    host = _require(host if host is not None else _safe(socket.gethostname), "host name")
    home = _require(home if home is not None else _safe(lambda: str(Path.home())), "home directory")
    pats = [
        Pattern("username", _word_pattern(user), f"by {user} today"),
        Pattern("hostname", _word_pattern(host), f"on {host}:"),
    ]
    for i, v in enumerate(sorted(_path_variants(home))):
        pats.append(Pattern("home-path", re.compile(re.escape(v), re.IGNORECASE), f"at {v}/x"))
    env_extra = [e for e in os.environ.get(EXTRA_ENV, "").split(",") if e.strip()]
    for e in (extra or []) + env_extra:
        e = _require(e, "extra identifier")
        pats.append(Pattern("extra-identifier", _word_pattern(e), f"x {e} y"))
    return pats


def self_test(patterns: list[Pattern]) -> None:
    if not patterns:
        raise PrivacyCheckError("no privacy patterns; refusing to report 'clean'")
    for p in patterns:
        if not p.regex.pattern or not p.regex.search(p.canary):
            raise PrivacyCheckError(f"privacy pattern {p.label!r} failed its self-test")
    if not EMAIL_RE.search("mail me at canary.person@example.org"):
        raise PrivacyCheckError("email pattern failed its self-test")


def _safe(fn) -> str:
    try:
        return fn() or ""
    except Exception:
        return ""


def scan_text(path: str, text: str, patterns: list[Pattern], *, emails: bool) -> list[Finding]:
    out: list[Finding] = []
    for lineno, line in enumerate(text.splitlines(), 1):
        for p in patterns:
            if p.regex.search(line):
                out.append(Finding(path, lineno, p.label))
        if emails and EMAIL_RE.search(line):
            out.append(Finding(path, lineno, "email"))
    return out


def _git(repo: Path, *args: str) -> bytes:
    proc = subprocess.run(["git", *args], cwd=repo, capture_output=True)
    if proc.returncode != 0:
        raise PrivacyCheckError(f"git {' '.join(args[:2])} failed: {proc.stderr.decode(errors='replace')[:200]}")
    return proc.stdout


def staged_files(repo: Path) -> list[tuple[str, bytes]]:
    names = _git(repo, "diff", "--cached", "--name-only", "-z", "--diff-filter=ACMR").split(b"\x00")
    return [(n.decode("utf-8"), _git(repo, "show", f":{n.decode('utf-8')}")) for n in names if n]


def tracked_files(repo: Path) -> list[tuple[str, bytes]]:
    names = _git(repo, "ls-files", "-z").split(b"\x00")
    return [(n.decode("utf-8"), (repo / n.decode("utf-8")).read_bytes()) for n in names if n
            and (repo / n.decode("utf-8")).is_file()]


def check_files(files: list[tuple[str, bytes]], patterns: list[Pattern], repo: Path) -> list[Finding]:
    self_test(patterns)
    findings: list[Finding] = []
    corpus_touched = False
    for path, data in files:
        text = data.decode("utf-8", errors="replace")
        in_corpus = path.startswith(CORPUS_PREFIX)
        corpus_touched |= in_corpus
        findings += scan_text(path, text, patterns, emails=in_corpus)
    if corpus_touched and (repo / "corpus" / "samples").is_dir():
        from .corpus.verify import verify_corpus

        for sid, probs in verify_corpus(repo / "corpus" / "samples").items():
            findings += [Finding(f"corpus/samples/{sid}", 0, f"verify: {p.split(':')[0]}") for p in probs]
    return findings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m squeeze_or_break.privacy")
    scope = ap.add_mutually_exclusive_group(required=True)
    scope.add_argument("--staged", action="store_true", help="check staged files (pre-commit)")
    scope.add_argument("--all", action="store_true", help="check all tracked files")
    ap.add_argument("--repo", default=".", help="repository root")
    args = ap.parse_args(argv)
    repo = Path(args.repo).resolve()
    try:
        patterns = machine_patterns()
        files = staged_files(repo) if args.staged else tracked_files(repo)
        findings = check_files(files, patterns, repo)
    except PrivacyCheckError as e:
        print(f"sob privacy: ERROR: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # 예상 못 한 실패도 통과가 아니다
        print(f"sob privacy: ERROR: unexpected {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    for f in findings:
        print(f"sob privacy: {f.path}:{f.line}: {f.label}", file=sys.stderr)
    if findings:
        print(f"sob privacy: {len(findings)} finding(s); values are not shown", file=sys.stderr)
        return 1
    print(f"sob privacy: OK ({len(files)} file(s), {len(patterns)} pattern(s))")
    return 0


if __name__ == "__main__":
    sys.exit(main())
