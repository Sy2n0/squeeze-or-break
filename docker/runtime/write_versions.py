"""Record the tool versions inside the image in /opt/sob/versions.json (run at build time).

    python /opt/sob/write_versions.py                       # base runtime (python, pip, git, OS, packages)
    python /opt/sob/write_versions.py --tool rtk -- rtk --version   # a tool layer appends its own version
"""

import hashlib
import json
import platform
import shutil
import subprocess
import sys
from pathlib import Path

PATH = Path("/opt/sob/versions.json")


def run(*cmd: str) -> str:
    return subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.strip()


def os_release() -> dict:
    out = {}
    for line in Path("/etc/os-release").read_text().splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k] = v.strip('"')
    return {"pretty_name": out.get("PRETTY_NAME"), "version_id": out.get("VERSION_ID")}


def main(argv: list[str]) -> None:
    data = json.loads(PATH.read_text()) if PATH.exists() else {}
    if argv and argv[0] == "--tool":
        name, cmd = argv[1], argv[argv.index("--") + 1:]
        data.setdefault("tools", {})[name] = run(*cmd)
    else:
        freeze = run(sys.executable, "-m", "pip", "freeze", "--all")
        data.update({
            "python": platform.python_version(),
            "pip": run(sys.executable, "-m", "pip", "--version").split()[1],
            "git": run("git", "--version"),
            "node": run("node", "--version") if shutil.which("node") else None,
            "npm": run("npm", "--version") if shutil.which("npm") else None,
            "libfaketime": (run("dpkg-query", "-W", "-f=${Version}", "libfaketime")
                            if shutil.which("dpkg-query") else None),
            "os": os_release(),
            "arch": platform.machine(),
            "packages_sha256": hashlib.sha256(freeze.encode()).hexdigest(),
            "packages": {p.split("==")[0].lower(): p.split("==")[1]
                         for p in freeze.splitlines() if "==" in p},
            "tools": {},
        })
    PATH.parent.mkdir(parents=True, exist_ok=True)
    PATH.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")


if __name__ == "__main__":
    main(sys.argv[1:])
