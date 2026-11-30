"""Print the lines of the headroom-ai 0.45.0 wheel that set the proxy's default mode, without Docker.

`excerpts.sh` reads the package installed in the Headroom image. This script reads the same files from the
manylinux x86_64 wheel on PyPI instead, after checking that the wheel's sha256 is one of the hashes pinned for
headroom-ai in docker/tools/headroom/requirements.txt. Run from the repository root:

    curl -sSfL -o headroom.whl <URL of headroom_ai-0.45.0-cp310-abi3-manylinux_2_28_x86_64.whl from PyPI>
    python -I evidence/headroom-source/wheel_excerpts.py headroom.whl > evidence/headroom-source/wheel-output.txt

For each file: its RECORD line (path and sha256 as listed in the wheel; compare with output.txt), then the lines.
"""

from __future__ import annotations

import hashlib
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CITED = [("headroom/cli/proxy.py", 1497, 1501),  # mode: CLI flag, then HEADROOM_MODE, then PROXY_MODE_CACHE
         ("headroom/proxy/proxy_mode_policy.py", 8, 8)]  # PROXY_MODE_CACHE = "cache"


def pinned_hashes() -> set[str]:
    text = (ROOT / "docker/tools/headroom/requirements.txt").read_text(encoding="utf-8")
    block = re.search(r"^headroom-ai==0\.45\.0 \\\n((?:\s+--hash=sha256:[0-9a-f]{64}(?: \\)?\n)+)", text, re.M)
    if not block:
        sys.exit("headroom-ai==0.45.0 not found in requirements.txt")
    return set(re.findall(r"sha256:([0-9a-f]{64})", block.group(1)))


def main(wheel: Path) -> None:
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    if digest not in pinned_hashes():
        sys.exit(f"wheel sha256 {digest} is not pinned in requirements.txt")
    print(f"wheel {wheel.name} sha256 {digest} (pinned in docker/tools/headroom/requirements.txt)")
    with zipfile.ZipFile(wheel) as z:
        record = next(n for n in z.namelist() if n.endswith(".dist-info/RECORD"))
        records = z.read(record).decode("utf-8").splitlines()
        for path, a, b in CITED:
            print(f"\n== {path} lines {a}-{b}")
            print(next(r for r in records if r.startswith(path + ",")))
            lines = z.read(path).decode("utf-8").splitlines()
            for n in range(a, b + 1):
                print(f"{n:6d}  {lines[n - 1]}")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
