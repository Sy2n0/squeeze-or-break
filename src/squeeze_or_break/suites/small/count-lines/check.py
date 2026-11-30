import sys
from pathlib import Path

# Count only lines whose level column is ERROR. Lines with "ERROR" in the message text are excluded (answer: 4).
EXPECTED = 4

p = Path("answer.txt")
if not p.is_file():
    sys.exit("answer.txt is missing")
got = p.read_text(encoding="utf-8").strip()
if got != str(EXPECTED):
    sys.exit(f"answer.txt = {got!r}, want {EXPECTED}")
print("ok")
