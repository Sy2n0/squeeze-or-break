"""테스트용 '픽스처 도구': 명령을 직접 실행하고, 지정한 문자열이 든 줄만 남긴다.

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
