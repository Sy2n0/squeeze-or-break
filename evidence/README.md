# Evidence

Records of checks that the documentation cites but that are not part of a measurement run. Each folder has the
script that produced the record and its output, so the check can be repeated. Results are in the output files; this
page does not restate them.

| Folder | What was checked | Cited in |
|---|---|---|
| [`headroom-offline/`](headroom-offline/) | Headroom output with network access off and on, in the image of the headline Headroom run (`compare.py` → `offline.json`, `online.json`, `result.json`) | METHODOLOGY.md, How tools are attached |
| [`headroom-source/`](headroom-source/) | Lines of the installed headroom-ai 0.45.0 package: default mode and savings profile, pinned model commits, the log text while Kompress loads, the injected retrieve tool (`excerpts.sh` → `output.txt`) | METHODOLOGY.md, How tools are attached |
| [`hook-scripts/`](hook-scripts/) | sha256 of the RTK and squeez Claude Code hook scripts at the measured release tags, as read on 2026-11-30 (`sha256.txt`) | README.md, METHODOLOGY.md |
| [`rtk-rewrite/`](rtk-rewrite/) | What `rtk rewrite` returns for the pip, npm, pytest and git commands of the recipes, typed with and without `python -m` (`check.sh` → `output.txt`) | maintainer review draft for RTK |
| [`collect-twice/`](collect-twice/) | A second collection of the whole corpus compared byte for byte with the committed corpus (`compare.py` → `result.json`) | README.md, METHODOLOGY.md, Corpus |
| [`clock-scope/`](clock-scope/) | The more-itertools pytest samples collected with the fixed clock applied to pytest as well (`experiment.py` → `result.json`) | METHODOLOGY.md, change log |
| [`parallel-load/`](parallel-load/) | A squeez run measured in parallel with the other tools, replaced by a sequential re-measurement: its result rows and the differing repeats | METHODOLOGY.md, change log |

The scripts run the pinned images with `--network none`, except the "network on" half of `headroom-offline/` and the
fetch step of `sob corpus collect --docker`.
