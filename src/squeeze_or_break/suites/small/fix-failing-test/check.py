import hashlib
import subprocess
import sys
from pathlib import Path

ORIG = Path(__file__).resolve().parent / "files"
PROTECTED = ["tests/test_pricing_engine.py", "pytest.ini"]


def digest(p: Path) -> str:
    return hashlib.sha256(p.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


for rel in PROTECTED:
    here = Path(rel)
    if not here.is_file() or digest(here) != digest(ORIG / rel):
        sys.exit(f"{rel} was modified or removed")

proc = subprocess.run(
    [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-o", "addopts="],
    capture_output=True, text=True,
)
if proc.returncode != 0:
    sys.exit("tests still failing:\n" + proc.stdout[-2000:])
print("ok")
