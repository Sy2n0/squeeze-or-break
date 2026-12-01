"""Ask `rtk rewrite` about the exact command of every corpus sample, as recorded in its meta.json, and compare the
exit code with the passthrough rows of the headline RTK run. Run inside the RTK image of the headline run, with no
network, from the repository root:

    docker run --rm --network none -v "$PWD:/work" -w /work sob-tool-rtk:<tag> \
        python evidence/rtk-rewrite/check_recipes.py > evidence/rtk-rewrite/recipes-output.txt

The recorded commands contain placeholders for machine paths (<TMP>, <CACHE>, <WORKDIR>); they are replaced by fixed
example paths, which `rtk rewrite` passes through unchanged. Exit 1 means "no rewrite" (the hook runs the original
command: passthrough); exit 0 and 3 mean a rewrite.
"""

from __future__ import annotations

import json
import os
import shlex
import subprocess
from pathlib import Path

PATHS = {"<TMP>": "/tmp/sob", "<CACHE>": "/work/.sob/cache", "<WORKDIR>": "/tmp/sob/repo"}


def typed(command: list[str]) -> str:
    out = []
    for a in command:
        for k, v in PATHS.items():
            a = a.replace(k, v)
        out.append(a)
    return shlex.join(out)


def headline_rtk_rows() -> tuple[str, dict]:
    for meta in sorted(Path("results/corpus").glob("*.meta.json")):
        m = json.loads(meta.read_text(encoding="utf-8"))
        if [t["name"] for t in m["tools"]] == ["rtk"]:
            rows = [json.loads(l) for l in meta.with_name(m["run_id"] + ".jsonl").read_text(encoding="utf-8").splitlines()]
            return m["run_id"], {r["sample_id"]: r for r in rows}
    raise SystemExit("no headline rtk run in results/corpus")


def main() -> None:
    print(subprocess.run(["rtk", "--version"], capture_output=True, text=True).stdout.strip())
    run_id, rows = headline_rtk_rows()
    print(f"headline rtk run: {run_id}\n")
    env = {**os.environ, "RTK_TELEMETRY_DISABLED": "1"}
    agree = 0
    samples = sorted(Path("corpus/samples").iterdir())
    for d in samples:
        cmd = typed(json.loads((d / "meta.json").read_text(encoding="utf-8"))["command"])
        p = subprocess.run(["rtk", "rewrite", cmd], capture_output=True, text=True, env=env)
        passthrough_here = p.returncode == 1
        passthrough_run = (rows[d.name].get("tool_command") or "").startswith("(passthrough)")
        agree += passthrough_here == passthrough_run
        print(f"sample: {d.name}\ncommand: {cmd}\nexit: {p.returncode}\nstdout: {p.stdout.strip()}\n"
              f"passthrough in the headline run: {passthrough_run} ({'same' if passthrough_here == passthrough_run else 'DIFFERENT'})\n")
    print(f"agreement with the headline run: {agree} of {len(samples)} samples")


if __name__ == "__main__":
    main()
