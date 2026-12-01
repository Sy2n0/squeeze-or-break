"""Compare two Headroom runs measured in different images: every stored output file and every row field.

The Headroom image definition changed only to copy the license files of the wheel into /opt/sob/licenses/headroom/
(METHODOLOGY.md change log, 2026-12-01). The headline run was measured again in the new image; this script compares it
with the previous headline run, read from the git commit that still has it. Run from the repository root:

    python -I evidence/headroom-image-change/compare.py 9471040 20261130T105416Z-corpus-3d4fea \
        20261130T235833Z-corpus-c42667 > evidence/headroom-image-change/result.json
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

RESULTS = "results/corpus"


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], capture_output=True, check=True).stdout


def old_files(commit: str, run_id: str) -> dict[str, str]:
    names = git("ls-tree", "-r", "--name-only", commit, f"{RESULTS}/{run_id}/outputs/").decode().split()
    return {n.split("/outputs/", 1)[1]: hashlib.sha256(git("show", f"{commit}:{n}")).hexdigest() for n in names}


def new_files(run_id: str) -> dict[str, str]:
    base = Path(RESULTS) / run_id / "outputs"
    return {p.relative_to(base).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(base.rglob("*")) if p.is_file()}


def rows(text: str) -> dict[str, dict]:
    return {r["sample_id"]: r for r in (json.loads(l) for l in text.splitlines() if l.strip())}


def main(commit: str, old: str, new: str) -> None:
    a, b = old_files(commit, old), new_files(new)
    ra = rows(git("show", f"{commit}:{RESULTS}/{old}.jsonl").decode("utf-8"))
    rb = rows((Path(RESULTS) / f"{new}.jsonl").read_text(encoding="utf-8"))
    ma = json.loads(git("show", f"{commit}:{RESULTS}/{old}.meta.json"))
    mb = json.loads((Path(RESULTS) / f"{new}.meta.json").read_text(encoding="utf-8"))
    field_diffs = sorted({f"{s}.{k}" for s in ra for k in ra[s] if k != "run_id" and ra[s][k] != rb.get(s, {}).get(k)})
    print(json.dumps({
        "old_run": old, "old_commit": commit, "old_image": ma["runtime"]["image"],
        "new_run": new, "new_image": mb["runtime"]["image"],
        "output_files": {"old": len(a), "new": len(b), "only_in_old": sorted(set(a) - set(b)),
                         "only_in_new": sorted(set(b) - set(a)),
                         "content_differs": sorted(k for k in set(a) & set(b) if a[k] != b[k])},
        "rows": {"old": len(ra), "new": len(rb), "fields_differing_except_run_id": field_diffs},
    }, indent=2))


if __name__ == "__main__":
    main(*sys.argv[1:4])
