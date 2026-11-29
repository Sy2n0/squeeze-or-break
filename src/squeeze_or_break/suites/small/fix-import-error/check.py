import hashlib
import subprocess
import sys
from pathlib import Path

ORIG = Path(__file__).resolve().parent / "files"


def digest(p: Path) -> str:
    return hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


if not Path("textutil.py").is_file() or digest(Path("textutil.py")) != digest(ORIG / "textutil.py"):
    sys.exit("textutil.py was modified or removed")

proc = subprocess.run([sys.executable, "report.py"], capture_output=True, text=True)
if proc.returncode != 0:
    sys.exit("report.py still fails:\n" + proc.stderr[-1500:])
want = ["north   $12,345.67", "south   $980.00", "east    -$15.00", "west    $0.00"]
got = [ln.rstrip() for ln in proc.stdout.splitlines()]
if got != want:
    sys.exit(f"unexpected output: {got!r}")
print("ok")
