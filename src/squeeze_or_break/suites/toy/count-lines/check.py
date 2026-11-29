import sys
from pathlib import Path

# 레벨 칸이 ERROR인 줄만 센다. 메시지 본문에 "ERROR"가 들어간 줄은 제외 (정답 4).
EXPECTED = 4

p = Path("answer.txt")
if not p.is_file():
    sys.exit("answer.txt is missing")
got = p.read_text(encoding="utf-8").strip()
if got != str(EXPECTED):
    sys.exit(f"answer.txt = {got!r}, want {EXPECTED}")
print("ok")
