"""Fetch the HF model files listed in models.lock.json at their pinned commits and verify sha256 (image build only, network allowed).

    python fetch_models.py models.lock.json

lock format: {"models": [{"repo": "...", "revision": "<40-char commit SHA>", "license": "...",
                          "files": {"<path in repo>": "<sha256>"}}]}
Fails if a hash differs or a revision is not a 40-char SHA. Cache location is HF_HOME (the layout Headroom's cache-only reader expects).
"""

import hashlib
import json
import re
import sys
from pathlib import Path


def main(lock_path: str) -> int:
    from huggingface_hub import hf_hub_download

    lock = json.loads(Path(lock_path).read_text(encoding="utf-8"))
    for m in lock.get("models", []):
        if not re.fullmatch(r"[0-9a-f]{40}", m["revision"]):
            print(f"{m['repo']}: revision must be a 40-char commit SHA", file=sys.stderr)
            return 1
        for name, want in sorted(m["files"].items()):
            p = Path(hf_hub_download(m["repo"], name, revision=m["revision"]))
            got = hashlib.sha256(p.read_bytes()).hexdigest()
            if got != want:
                print(f"{m['repo']}@{m['revision'][:12]}/{name}: sha256 {got} != {want}", file=sys.stderr)
                return 1
            print(f"ok {m['repo']}@{m['revision'][:12]}/{name}")
    tk = lock.get("tiktoken", {}).get("files", {})
    if tk:
        import os
        import urllib.request

        cache = Path(os.environ["TIKTOKEN_CACHE_DIR"])
        cache.mkdir(parents=True, exist_ok=True)
        for url, want in sorted(tk.items()):
            data = urllib.request.urlopen(url, timeout=120).read()
            got = hashlib.sha256(data).hexdigest()
            if got != want:
                print(f"{url}: sha256 {got} != {want}", file=sys.stderr)
                return 1
            (cache / hashlib.sha1(url.encode()).hexdigest()).write_bytes(data)  # tiktoken's cache file naming rule
            print(f"ok {url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
