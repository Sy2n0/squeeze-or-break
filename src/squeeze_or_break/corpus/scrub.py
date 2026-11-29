"""수집한 출력에서 기계·개인 식별 정보를 자리표시자로 바꾼다.

- 경로: 작업 폴더 → <WORKDIR>, 파이썬 환경 → <PYENV>, 임시 폴더 → <TMP>, 홈 → <HOME>
- 사용자명 → <USER>, 호스트명 → <HOST>
- git 작성자·커미터·트레일러(Co-authored-by 등)의 이름 → <AUTHOR>, 모든 이메일 → <EMAIL>
- 줄 끝은 LF, ANSI 색상 코드는 제거

출력 원문과 정답(facts)에 **같은 함수**를 적용해 둘이 어긋나지 않게 한다.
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

# 마지막 도메인 라벨은 영문 2자 이상이어야 이메일로 본다.
# "eslint@10.0.2", "left-pad@1.3.0" 같은 npm/패키지의 이름@버전은 이메일이 아니다 (예전 규칙은 이것까지 지웠다).
# 앞부분은 영숫자로 시작해야 한다: diff의 "+@click.argument(...)"(추가 줄 기호 + 데코레이터)는 이메일이 아니다.
EMAIL_RE = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9][A-Za-z0-9._%+-]*@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}\b")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
PLACEHOLDERS = ("<WORKDIR>", "<PYENV>", "<TMP>", "<HOME>", "<USER>", "<HOST>", "<AUTHOR>", "<EMAIL>")


def _path_variants(p: str) -> set[str]:
    """Windows 경로는 C:\\a\\b, C:/a/b, /c/a/b(Git Bash), 소문자 드라이브 형태로도 나타난다."""
    out = {p, p.replace("\\", "/"), p.replace("/", "\\")}
    m = re.match(r"^([A-Za-z]):[\\/](.*)$", p)
    if m:
        drive, rest = m.group(1), m.group(2).replace("\\", "/")
        out |= {f"/{drive.lower()}/{rest}", f"/{drive.upper()}/{rest}",
                f"{drive.lower()}:/{rest}", f"{drive.lower()}:\\{rest.replace('/', chr(92))}"}
    return {v.rstrip("\\/") for v in out if len(v.rstrip("\\/")) > 3}


@dataclass
class Scrubber:
    paths: list[tuple[str, str]] = field(default_factory=list)  # (실제 경로, 자리표시자)
    words: list[tuple[str, str]] = field(default_factory=list)  # (사용자명·이름, 자리표시자)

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
        # 긴 것부터 바꿔야 /a/b/c 가 /a/b 보다 먼저 잡힌다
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
    """저장소 전체 이력에서 작성자·커미터·트레일러의 이름과 이메일을 모은다."""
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
    # GitHub 웹 커밋의 공통 커미터 이름은 사람이 아니지만 지워도 해가 없다
    return {n for n in names if n.strip()}, {e for e in emails if e.strip()}
