"""Reproducibility check: collect the corpus a second time and compare it with the committed corpus byte for byte.

Run on the host from the repository root, after the committed corpus was collected with `sob corpus collect --docker`:

    uv run sob corpus collect --docker --out .sob/evidence/collect-2
    uv run python evidence/collect-twice/compare.py .sob/evidence/collect-2

Writes `result.json` next to this script: per sample the sha256 of `output.txt` and `facts.json` in both
collections, the image each was collected with, and the list of samples that differ. Same machine, same image and
recipes; a different machine is not covered by this check.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
FILES = ("output.txt", "facts.json")


def digest(d: Path) -> dict:
    out = {f: hashlib.sha256((d / f).read_bytes()).hexdigest() for f in FILES}
    meta = json.loads((d / "meta.json").read_text(encoding="utf-8"))
    out["image_id"] = (meta.get("image") or {}).get("id")
    return out


def main(second: Path) -> int:
    first = ROOT / "corpus" / "samples"
    a = {d.name: digest(d) for d in sorted(first.iterdir()) if (d / "meta.json").is_file()}
    b = {d.name: digest(d) for d in sorted(second.iterdir()) if (d / "meta.json").is_file()}
    differ = sorted(k for k in a.keys() | b.keys()
                    if k not in a or k not in b or any(a[k][f] != b[k][f] for f in FILES))
    res = {"compared_files": list(FILES), "samples_committed": len(a), "samples_second": len(b),
           "differ": differ, "committed": a, "second": b}
    (HERE / "result.json").write_text(json.dumps(res, indent=2, sort_keys=True) + "\n", encoding="utf-8",
                                      newline="\n")
    print(f"committed {len(a)}, second {len(b)}, differ {differ}")
    return 1 if differ else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
