"""Compare Headroom output with network access off and on, in the image used for the headline Headroom run.

Run on the host from the repository root:

    uv run python evidence/headroom-offline/compare.py

It starts the `sob-tool-headroom` image twice and compresses every corpus sample once per mode with the same code
as `sob corpus measure` (`HeadroomCompressor.compress`):

- offline: `--network none`, HEADROOM_OFFLINE=1, HF_HUB_OFFLINE=1, TRANSFORMERS_OFFLINE=1 (the measurement setting)
- online:  `--network bridge`, those three variables not set (SOB_HEADROOM_ONLINE=1)

Each mode writes `<mode>.json` next to this script: the image, the network interfaces seen inside the container,
and per sample the sha256 and UTF-8 byte count of the compressed text (or the error). `result.json` lists the
samples whose outputs differ. Texts are not stored; they are the same as the headline run's when the sha256 matches.
Proxy logs are kept under .sob/evidence/headroom-logs/<mode>/ (not committed).
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def inside(mode: str) -> None:
    from squeeze_or_break.containers import observed_interfaces
    from squeeze_or_break.corpus import load_corpus
    from squeeze_or_break.corpus.headroom_proxy import HeadroomCompressor

    if mode == "online":
        os.environ["SOB_HEADROOM_ONLINE"] = "1"
    os.environ["SOB_HEADROOM_KEEP_LOG"] = str(ROOT / ".sob" / "evidence" / "headroom-logs" / mode)
    comp = HeadroomCompressor()
    rows = {}
    for s in load_corpus(ROOT / "corpus" / "samples"):
        c = comp.compress(s)
        b = c.text.encode("utf-8")
        rows[s.sample_id] = ({"error": c.error} if c.error else
                             {"sha256": hashlib.sha256(b).hexdigest(), "bytes": len(b)})
        print(mode, s.sample_id, rows[s.sample_id], flush=True)
    out = {"mode": mode, "network": os.environ.get("SOB_NETWORK"), "interfaces": observed_interfaces(),
           "image": json.loads(os.environ.get("SOB_IMAGE_JSON", "null")), "version": comp.version(),
           # the variables the proxy process gets (HeadroomCompressor.proxy_env), not this process's environment
           "proxy_offline_env": {k: v for k, v in comp.proxy_env(Path("/tmp/x")).items()
                                 if k in ("HEADROOM_OFFLINE", "HF_HUB_OFFLINE", "TRANSFORMERS_OFFLINE")},
           "online_flag": os.environ.get("SOB_HEADROOM_ONLINE"), "samples": rows}
    (HERE / f"{mode}.json").write_text(json.dumps(out, indent=2, sort_keys=True) + "\n", encoding="utf-8",
                                       newline="\n")


def host() -> None:
    from squeeze_or_break import containers as C

    d = C.docker_bin()
    ref, info = C.ensure_image(d, C.TOOLS["headroom"], ROOT)
    cmd = ["python", "evidence/headroom-offline/compare.py", "--inside"]
    for mode, net in (("offline", "none"), ("online", "bridge")):
        args = C.run_args(d, ref, ROOT, [*cmd, mode], image_info=info, network=net)
        if subprocess.run(args).returncode != 0:
            sys.exit(f"{mode} run failed")
    off, on = (json.loads((HERE / f"{m}.json").read_text(encoding="utf-8")) for m in ("offline", "online"))
    differ = sorted(k for k in off["samples"] if off["samples"][k] != on["samples"].get(k))
    errors = sorted(k for m in (off, on) for k, v in m["samples"].items() if "error" in v)
    res = {"image": info, "samples": len(off["samples"]), "differ": differ, "errors": errors,
           "offline_interfaces": off["interfaces"], "online_interfaces": on["interfaces"]}
    (HERE / "result.json").write_text(json.dumps(res, indent=2, sort_keys=True) + "\n", encoding="utf-8",
                                      newline="\n")
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--inside":
        inside(sys.argv[2])
    else:
        host()
