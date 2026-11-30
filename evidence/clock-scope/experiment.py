"""Why the fixed clock is applied only to `git` and `ls`: run the more-itertools pytest samples with the clock on.

Run on the host from the repository root (after `sob corpus collect --docker`, which fills the repo cache):

    uv run python evidence/clock-scope/experiment.py

For each variant it starts sob-runtime with `--network none` and collects the more-itertools pytest samples with the
collector's libfaketime settings applied to pytest too (in the real collector only git and ls get them):

- frozen:  FAKETIME="<pinned commit time + 1 day>" (as used for git and ls)
- running: FAKETIME="@<pinned commit time + 1 day>" (the clock starts there and advances)
- off:     no clock (the setting used for the committed corpus)

Each variant has a time limit (TIMEOUT_S). `result.json` records per variant and sample: the exit status of the
collection, whether it hit the time limit, and the failed test ids reported by pytest (from the facts plugin).
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
RECIPE = "corpus/recipes/more-itertools.yaml"
SAMPLES = ["more-itertools-pytest-windowed-padding", "more-itertools-pytest-chunked-strict"]
TIMEOUT_S = 300


def inside(variant: str) -> None:
    from squeeze_or_break.corpus import Collector, load_recipe

    class ClockedCollector(Collector):
        def needs_clock(self, spec) -> bool:  # the experiment: clock for every command
            return variant != "off"

        def _clocked(self, env, repo):
            env = super()._clocked(env, repo)
            if variant == "running":
                self._clock_env = {**self._clock_env, "FAKETIME": "@" + self._clock_env["FAKETIME"]}
            return env

    out = {}
    for s in ClockedCollector(load_recipe(ROOT / RECIPE), recipe_path=ROOT / RECIPE).collect(
            set(SAMPLES), repo_cache=ROOT / ".sob" / "cache" / "repos"):
        out[s.sample_id] = {"failed_tests": sorted(f.value for f in s.facts if f.kind == "test_id"),
                            "exit_code": s.meta.get("exit_code"), "clock_env": s.meta.get("clock")}
    print("RESULT " + json.dumps(out, sort_keys=True), flush=True)


def host() -> None:
    from squeeze_or_break import containers as C

    d = C.docker_bin()
    ref, info = C.ensure_image(d, C.RUNTIME, ROOT)
    res = {"image": info, "timeout_s": TIMEOUT_S, "samples": SAMPLES, "variants": {}}
    for variant in ("off", "frozen", "running"):
        args = C.run_args(d, ref, ROOT, ["timeout", str(TIMEOUT_S), "python", "evidence/clock-scope/experiment.py",
                                         "--inside", variant], image_info=info, network="none",
                          env={"SOB_COLLECTOR_RUNTIME": "docker"})
        p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace")
        line = next((l for l in p.stdout.splitlines() if l.startswith("RESULT ")), None)
        res["variants"][variant] = {
            "exit_status": p.returncode, "timed_out": p.returncode == 124,
            "samples": json.loads(line[len("RESULT "):]) if line else None,
            "stderr_tail": p.stderr.strip().splitlines()[-3:] if line is None else [],
        }
        print(variant, json.dumps(res["variants"][variant])[:400], flush=True)
    (HERE / "result.json").write_text(json.dumps(res, indent=2, sort_keys=True) + "\n", encoding="utf-8",
                                      newline="\n")


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--inside":
        inside(sys.argv[2])
    else:
        host()
