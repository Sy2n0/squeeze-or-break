"""Lines of the tokenjuice 0.11.2 npm package that METHODOLOGY.md cites (how its Claude Code hook builds the command).

Downloads the package tarball from the npm registry, checks it against the sha512 integrity pinned in
docker/tools/tokenjuice/Dockerfile (refuses any other file), and prints the cited line ranges with each file's sha256.
Needs network access; run from the repository root:

    python -I evidence/tokenjuice-source/excerpts.py > evidence/tokenjuice-source/output.txt
"""

from __future__ import annotations

import base64
import datetime
import hashlib
import io
import re
import tarfile
import urllib.request
from pathlib import Path

CITED = [
    ("package/dist/hosts/claude-code/index.js", 10, 12),    # hook subcommand and timeout
    ("package/dist/hosts/claude-code/index.js", 32, 43),    # the PreToolUse entry the install writes
    ("package/dist/hosts/claude-code/index.js", 122, 130),  # which shell wraps the command
    ("package/dist/hosts/claude-code/index.js", 234, 273),  # the PreToolUse hook: updatedInput.command
    ("package/dist/hosts/shared/pre-tool-wrap.js", 103, 120),  # the wrapped command and --keep-failures
]


def main() -> None:
    dockerfile = (Path(__file__).resolve().parents[2] / "docker/tools/tokenjuice/Dockerfile").read_text(encoding="utf-8")
    version = re.search(r"^ARG TOKENJUICE_VERSION=(\S+)$", dockerfile, re.M).group(1)
    integrity = re.search(r"^ARG TOKENJUICE_INTEGRITY=(\S+)$", dockerfile, re.M).group(1)
    url = f"https://registry.npmjs.org/tokenjuice/-/tokenjuice-{version}.tgz"
    req = urllib.request.Request(url, headers={"User-Agent": "squeeze-or-break-evidence"})
    with urllib.request.urlopen(req, timeout=300) as r:
        data = r.read()
    got = "sha512-" + base64.b64encode(hashlib.sha512(data).digest()).decode()
    if got != integrity:
        raise SystemExit(f"integrity mismatch: {got} (pinned {integrity})")
    print(f"checked {datetime.date.today().isoformat()}")
    print(f"tokenjuice {version} npm package {url}\nintegrity {integrity}: matches the pin in docker/tools/tokenjuice/Dockerfile")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
        for path, a, b in CITED:
            body = t.extractfile(path).read()
            print(f"\n== {path} lines {a}-{b} (sha256 {hashlib.sha256(body).hexdigest()})")
            for i, line in enumerate(body.decode("utf-8").splitlines()[a - 1:b], a):
                print(f"{i:5d}  {line}")


if __name__ == "__main__":
    main()
