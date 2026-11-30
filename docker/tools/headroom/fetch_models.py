"""models.lock.json에 적힌 HF 모델 파일을 고정 커밋으로 받고 sha256을 검증한다 (이미지 빌드 때만, 네트워크 허용).

    python fetch_models.py models.lock.json

lock 형식: {"models": [{"repo": "...", "revision": "<40자 커밋 SHA>", "license": "...",
                        "files": {"<저장소 안 경로>": "<sha256>"}}]}
해시가 다르거나 revision이 40자 SHA가 아니면 실패한다. 캐시 위치는 HF_HOME (Headroom의 cache-only 읽기와 같은 배치).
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
            (cache / hashlib.sha1(url.encode()).hexdigest()).write_bytes(data)  # tiktoken의 캐시 파일 이름 규칙
            print(f"ok {url}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1]))
