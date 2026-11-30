# Evidence

Records of checks that the documentation cites but that are not part of a measurement run. Each folder has the
script that produced the record and its output, so the check can be repeated. Results are in the output files; this
page does not restate them.

| Folder | What was checked | Cited in |
|---|---|---|
| [`headroom-offline/`](headroom-offline/) | Headroom output with network access off and on, in the image of the headline Headroom run (`compare.py` → `offline.json`, `online.json`, `result.json`) | METHODOLOGY.md, How tools are attached |
| [`headroom-source/`](headroom-source/) | Lines of the installed headroom-ai 0.45.0 package: default mode setting and savings profile, pinned model commits, the log text while Kompress loads, the injected retrieve tool (`excerpts.sh` → `output.txt`, run in the Headroom image); and the lines where the proxy resolves its default mode, read from the PyPI wheel whose sha256 is pinned in `docker/tools/headroom/requirements.txt` (`wheel_excerpts.py` → `wheel-output.txt`; its RECORD hash of `cli/proxy.py` equals the one in `output.txt`) | METHODOLOGY.md, How tools are attached |
| [`hook-scripts/`](hook-scripts/) | sha256 of the RTK and squeez Claude Code hook scripts at the measured release tags, as read on 2026-11-30 (`sha256.txt`) | README.md, METHODOLOGY.md |
| [`rtk-rewrite/`](rtk-rewrite/) | What `rtk rewrite` returns for the pip, npm, pytest and git commands of the recipes, typed with and without `python -m` (`check.sh` → `output.txt`) | METHODOLOGY.md, How tools are attached; maintainer review draft for RTK |
| [`collect-twice/`](collect-twice/) | A second collection of the whole corpus compared byte for byte with the committed corpus (`compare.py` → `result.json`) | README.md, METHODOLOGY.md, Corpus |
| [`clock-scope/`](clock-scope/) | The more-itertools pytest samples collected with the fixed clock applied to pytest as well (`experiment.py` → `result.json`) | METHODOLOGY.md, change log |
| [`tool-licenses/`](tool-licenses/) | License texts and metadata the tool admission decisions rest on: RTK, squeez and Headroom at the measured versions; Tamp's repository and package metadata; JFrog Boost's LICENSE and Preview Agreement excerpts (`check.py` → `output.txt`) | CONTRIBUTING.md; README.md, Tools under test; METHODOLOGY.md, Excluded tools and samples |
| [`parallel-load/`](parallel-load/) | The four runs (identity, headroom, squeez, rtk) measured in parallel and replaced by a sequential re-measurement: their result rows and metadata, and the outputs of every sample whose repeats differed (`<tool>-outputs/`) | METHODOLOGY.md, Determinism, Superseded runs and change log |

The scripts run the pinned images with `--network none`, except the "network on" half of `headroom-offline/`, the
fetch step of `sob corpus collect --docker`, `headroom-source/wheel_excerpts.py`, which runs on the host and reads a
wheel downloaded from PyPI (it refuses a wheel whose sha256 is not pinned), and `tool-licenses/check.py`, which fetches
license texts from the official sources.
