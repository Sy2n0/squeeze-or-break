"""A 'fixture tool' for tests: runs the command itself and keeps only lines containing the given strings.

    python filter_wrapper.py --keep FAILED --keep "::" -- <command...>
"""
import subprocess
import sys

args = sys.argv[1:]
sep = args.index("--")
keeps = [args[i + 1] for i, a in enumerate(args[:sep]) if a == "--keep"]
proc = subprocess.run(args[sep + 1:], stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
text = proc.stdout.decode("utf-8", errors="replace")
sys.stdout.write("\n".join(l for l in text.splitlines() if any(k in l for k in keeps)) + "\n")
sys.exit(proc.returncode)
