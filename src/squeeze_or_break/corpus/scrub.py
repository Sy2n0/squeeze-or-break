"""Replace machine and personal identifiers in collected output with placeholders.

- paths: working folder -> <WORKDIR>, Python environment -> <PYENV>, temp folder -> <TMP>, home -> <HOME>
- user name -> <USER>, host name -> <HOST>
- names of git authors, committers and trailers (Co-authored-by etc.) -> <AUTHOR>, **only in person fields**
  (see PERSON_FIELD_RULES): the same word elsewhere (a URL such as `https://github.com/github/...`, a directory
  called `admin`, a commit message) is left unchanged
- every email -> <EMAIL>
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


TRAILER_KEYS = ("Co-authored-by", "Signed-off-by", "Reviewed-by", "Acked-by", "Tested-by", "Reported-by",
                "Suggested-by", "Helped-by")
_FIELD_KEYS = "|".join(re.escape(k) for k in ("Author", "Commit", *TRAILER_KEYS))

# Where a git person name is replaced. Each rule is a regex with the groups (prefix)(name)(suffix); {name} is the
# alternation of known names. Nothing else is touched, so a name that is also an ordinary word survives elsewhere.
PERSON_FIELD_RULES = (
    # `Author: Name <email>`, `Commit: Name <email>` (git log/show --format=fuller) and trailer lines
    # (`Co-authored-by: Name <email>`), with or without the email
    r"(?im)^(\s*(?:" + _FIELD_KEYS + r")\s*:\s*)({name})(\s*<|\s*$)",
    # git's ident form anywhere: `Name <email>` (also after the email is already <EMAIL>)
    r"(?im)(^|(?<=[\s(\[,;:]))({name})(\s+<(?:[^<>\s]+@[^<>\s]+|<EMAIL>)>)",
    # the author as a bracketed field, `<Name>`, as `rtk git log` prints it at the end of a commit line
    r"(?i)(<)({name})(>)",
)


@dataclass
class Scrubber:
    paths: list[tuple[str, str]] = field(default_factory=list)  # (real path, placeholder)
    words: list[tuple[str, str]] = field(default_factory=list)  # (user or host name, placeholder): replaced as words
    people: list[str] = field(default_factory=list)  # git person names: replaced only in person fields (-> <AUTHOR>)
    emails: list[str] = field(default_factory=list)  # git emails: replaced everywhere (-> <EMAIL>)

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
            n = n.strip()
            if len(n) >= 2 and n not in PLACEHOLDERS and n not in self.people:
                self.people.append(n)
        for e in emails:
            e = e.strip()
            if len(e) >= 2 and e not in self.emails:
                self.emails.append(e)

    def scrub_people(self, text: str) -> str:
        if not self.people:
            return text
        names = "|".join(re.escape(n) for n in sorted(self.people, key=lambda n: (-len(n), n)))
        for rule in PERSON_FIELD_RULES:
            text = re.sub(rule.replace("{name}", names), lambda m: m.group(1) + "<AUTHOR>" + m.group(3), text)
        return text

    def __call__(self, text: str) -> str:
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        text = ANSI_RE.sub("", text)
        # replace longer ones first so /a/b/c is matched before /a/b. A path must end at a name boundary: /t/repo
        # is not a prefix of /t/report.json (that file is replaced through the shorter path /t instead).
        for real, ph in sorted(self.paths, key=lambda x: -len(x[0])):
            text = re.sub(re.escape(real) + r"(?![\w-])", ph.replace("\\", "\\\\"), text, flags=re.IGNORECASE)
        for real, ph in sorted(self.words, key=lambda x: -len(x[0])):
            text = re.sub(rf"(?<![\w.-]){re.escape(real)}(?![\w-])", ph, text, flags=re.IGNORECASE)
        # person names before emails: the `Name <email>` rule needs to see the email
        text = self.scrub_people(text)
        for e in sorted(self.emails, key=lambda e: -len(e)):
            text = text.replace(e, "<EMAIL>")
        return EMAIL_RE.sub("<EMAIL>", text)


def _safe(fn) -> str:
    try:
        return fn() or ""
    except Exception:
        return ""


TRAILER_RE = re.compile(
    r"^\s*(?:" + "|".join(re.escape(k) for k in TRAILER_KEYS) + r")"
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
    return {n for n in names if n.strip()}, {e for e in emails if e.strip()}
