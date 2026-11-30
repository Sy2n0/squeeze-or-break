"""Replace machine and personal identifiers in collected output with placeholders.

- paths: working folder -> <WORKDIR>, Python environment -> <PYENV>, temp folder -> <TMP>, home -> <HOME>
- user name -> <USER>, host name -> <HOST>
- names of git authors, committers and trailers (Co-authored-by etc.) -> <AUTHOR>, every email -> <EMAIL>
- line endings become LF; ANSI color codes are removed

The **same function** is applied to the output and to the facts, so the two never diverge.
"""

from __future__ import annotations

import getpass
import os
import re
import socket
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

# The last domain label must have at least 2 ASCII letters to count as an email.
# npm/package name@version such as "eslint@10.0.2" or "left-pad@1.3.0" is not an email (an earlier rule removed these too).
# The local part must start with a letter or digit: "+@click.argument(...)" in a diff (added-line marker + decorator) is not an email.
EMAIL_RE = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9][A-Za-z0-9._%+-]*@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}\b")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
PLACEHOLDERS = ("<WORKDIR>", "<PYENV>", "<TMP>", "<HOME>", "<USER>", "<HOST>", "<AUTHOR>", "<EMAIL>")


def _path_variants(p: str) -> set[str]:
    """Windows paths also appear as C:\\a\\b, C:/a/b, /c/a/b (Git Bash) and with a lowercase drive letter."""
    out = {p, p.replace("\\", "/"), p.replace("/", "\\")}
    m = re.match(r"^([A-Za-z]):[\\/](.*)$", p)
    if m:
        drive, rest = m.group(1), m.group(2).replace("\\", "/")
        out |= {f"/{drive.lower()}/{rest}", f"/{drive.upper()}/{rest}",
                f"{drive.lower()}:/{rest}", f"{drive.lower()}:\\{rest.replace('/', chr(92))}"}
    return {v.rstrip("\\/") for v in out if len(v.rstrip("\\/")) > 3}


@dataclass
class Scrubber:
    paths: list[tuple[str, str]] = field(default_factory=list)  # (real path, placeholder)
    words: list[tuple[str, str]] = field(default_factory=list)  # (user name or person name, placeholder)

    @classmethod
    def for_machine(cls, workdir: Path | None = None) -> "Scrubber":
        s = cls()
        if workdir is not None:
            s.add_path(str(Path(workdir).resolve()), "<WORKDIR>")
        for p in {sys.prefix, sys.base_prefix, os.path.dirname(sys.executable)}:
            s.add_path(p, "<PYENV>")
        s.add_path(tempfile.gettempdir(), "<TMP>")
        s.add_path(str(Path.home()), "<HOME>")
        for name, ph in ((_safe(getpass.getuser), "<USER>"), (_safe(socket.gethostname), "<HOST>")):
            if name and len(name) >= 3:
                s.add_word(name, ph)
        return s

    def add_path(self, path: str, placeholder: str) -> None:
        for v in _path_variants(path):
            self.paths.append((v, placeholder))

    def add_word(self, word: str, placeholder: str) -> None:
        word = word.strip()
        if len(word) >= 2 and word not in PLACEHOLDERS:
            self.words.append((word, placeholder))

    def add_git_people(self, names: set[str], emails: set[str]) -> None:
        for n in names:
            self.add_word(n, "<AUTHOR>")
        for e in emails:
            self.add_word(e, "<EMAIL>")

    def __call__(self, text: str) -> str:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        text = ANSI_RE.sub("", text)
        # replace longer ones first so /a/b/c is matched before /a/b
        for real, ph in sorted(self.paths, key=lambda x: -len(x[0])):
            text = re.sub(re.escape(real), ph.replace("\\", "\\\\"), text, flags=re.IGNORECASE)
        for real, ph in sorted(self.words, key=lambda x: -len(x[0])):
            if ph == "<EMAIL>":
                text = text.replace(real, ph)
            else:
                text = re.sub(rf"(?<![\w.-]){re.escape(real)}(?![\w-])", ph, text, flags=re.IGNORECASE)
        return EMAIL_RE.sub("<EMAIL>", text)


def _safe(fn) -> str:
    try:
        return fn() or ""
    except Exception:
        return ""


TRAILER_RE = re.compile(
    r"^\s*(?:Co-authored-by|Signed-off-by|Reviewed-by|Acked-by|Tested-by|Reported-by|Suggested-by|Helped-by)"
    r":\s*(.+?)\s*<([^>]+)>\s*$",
    re.IGNORECASE | re.MULTILINE,
)


def git_people(git: str, repo: Path, env: dict[str, str]) -> tuple[set[str], set[str]]:
    """Collect names and emails of authors, committers and trailers from the whole repository history."""
    import subprocess

    out = subprocess.run(
        [git, "log", "--all", "--format=%an%x00%ae%x00%cn%x00%ce%x00%B%x01"],
        cwd=repo, env=env, capture_output=True, check=True,
    ).stdout.decode("utf-8", errors="replace")
    names: set[str] = set()
    emails: set[str] = set()
    for rec in out.split("\x01"):
        parts = rec.strip("\n").split("\x00")
        if len(parts) < 5:
            continue
        an, ae, cn, ce, body = parts[0], parts[1], parts[2], parts[3], "\x00".join(parts[4:])
        names |= {an, cn}
        emails |= {ae, ce}
        for m in TRAILER_RE.finditer(body):
            names.add(m.group(1))
            emails.add(m.group(2))
    # the shared committer name of GitHub web commits is not a person, but removing it does no harm
    return {n for n in names if n.strip()}, {e for e in emails if e.strip()}
