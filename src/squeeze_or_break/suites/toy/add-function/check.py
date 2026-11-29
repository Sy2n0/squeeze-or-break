import importlib.util
import sys
from pathlib import Path

p = Path("mathutils.py").resolve()
if not p.is_file():
    sys.exit("mathutils.py is missing")
spec = importlib.util.spec_from_file_location("mathutils", p)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

if not hasattr(mod, "multiply"):
    sys.exit("multiply() is not defined")
cases = [((2, 3), 6), ((-4, 5), -20), ((0, 9), 0), ((1.5, 2), 3.0)]
for args, want in cases:
    got = mod.multiply(*args)
    if got != want:
        sys.exit(f"multiply{args} = {got!r}, want {want!r}")
if mod.add(2, 3) != 5:
    sys.exit("add() is broken")
print("ok")
