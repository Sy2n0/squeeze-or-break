"""Pre-commit privacy check (fail-closed).

Principle: if it cannot check, that is an error, not a pass.
- If the user name, host name or home path cannot be obtained or is too short (-> empty pattern), stop with an error (exit 2).
- After building the patterns, first check that each one catches a canary sentence containing its own identifier.
  If not, the checker is broken, so stop with an error.
- Matched values are never printed (only file, line number and kind).

Scope
- every staged text file: this machine's user name, host name, home path
- files under corpus/: the above + email-like strings + corpus invariants (verify)
- `--zip`: every file in a zip meant to be sent out (a maintainer review package): the above + email-like strings in
  every file

Exit codes: 0 clean, 1 findings, 2 cannot check (error). The git pre-commit hook (.githooks/pre-commit) blocks the commit unless 0.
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
EXTRA_ENV = "SOB_PRIVACY_EXTRA"  # extra comma-separated identifiers (can only add, never remove)
CORPUS_PREFIX = "corpus/"


class PrivacyCheckError(RuntimeError):
    """The check cannot run. Never treated as a pass."""


@dataclass(frozen=True)
class Pattern:
    label: str  # kind name for output (the value itself is never printed)
    regex: re.Pattern
    canary: str  # a sentence this pattern must catch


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
    """Build patterns from values that identify this machine. PrivacyCheckError if any of them cannot be obtained."""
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


def zip_files(path: Path) -> list[tuple[str, bytes]]:
    import zipfile

    try:
        with zipfile.ZipFile(path) as z:
            files = [(n, z.read(n)) for n in z.namelist() if not n.endswith("/")]
    except (OSError, zipfile.BadZipFile) as e:
        raise PrivacyCheckError(f"cannot read zip: {type(e).__name__}")
    if not files:
        raise PrivacyCheckError("zip has no files; refusing to report 'clean'")
    return files


def check_zip(files: list[tuple[str, bytes]], patterns: list[Pattern]) -> list[Finding]:
    """Every file is scanned for machine identifiers and email-like strings (the zip leaves this machine)."""
    self_test(patterns)
    findings: list[Finding] = []
    for path, data in files:
        findings += scan_text(path, data.decode("utf-8", errors="replace"), patterns, emails=True)
    return findings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m squeeze_or_break.privacy")
    scope = ap.add_mutually_exclusive_group(required=True)
    scope.add_argument("--staged", action="store_true", help="check staged files (pre-commit)")
    scope.add_argument("--all", action="store_true", help="check all tracked files")
    scope.add_argument("--zip", help="check every file in this zip (emails in all files)")
    ap.add_argument("--repo", default=".", help="repository root")
    args = ap.parse_args(argv)
    repo = Path(args.repo).resolve()
    try:
        patterns = machine_patterns()
        if args.zip:
            files = zip_files(Path(args.zip))
            findings = check_zip(files, patterns)
        else:
            files = staged_files(repo) if args.staged else tracked_files(repo)
            findings = check_files(files, patterns, repo)
    except PrivacyCheckError as e:
        print(f"sob privacy: ERROR: {e}", file=sys.stderr)
        return 2
    except Exception as e:  # an unexpected failure is not a pass either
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
