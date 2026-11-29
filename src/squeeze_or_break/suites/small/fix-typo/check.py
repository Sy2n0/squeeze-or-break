import sys
from pathlib import Path

p = Path("greeting.txt")
if not p.is_file():
    sys.exit("greeting.txt is missing")
got = p.read_text(encoding="utf-8").strip()
if got != "Hello, world!":
    sys.exit(f"unexpected content: {got!r}")
print("ok")
