"""Record the license terms that decide whether a tool can be measured (CONTRIBUTING.md, Adding a tool; METHODOLOGY.md,
Excluded tools and samples). Needs network access; run from the repository root:

    python -I evidence/tool-licenses/check.py > evidence/tool-licenses/output.txt

For each tool it prints the license text or metadata the decision rests on, fetched from the official source at
the measured version where one exists (otherwise the default branch, with the date of the check).

Email addresses in the printed text are replaced with <EMAIL>, as in the corpus (same pattern as EMAIL_RE in
src/squeeze_or_break/corpus/scrub.py), so the output can be shared without them; the license terms are unchanged.
"""

from __future__ import annotations

import datetime
import html
import json
import re
import urllib.request

UA = {"User-Agent": "squeeze-or-break-evidence"}
EMAIL_RE = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9][A-Za-z0-9._%+-]*@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}\b")


def get(url: str) -> str:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
        return r.read().decode("utf-8", errors="replace")


def head(title: str, url: str, text: str, n: int) -> None:
    print(f"\n== {title}\n{url}")
    for i, line in enumerate(text.splitlines()[:n], 1):
        print(f"{i:4d}  {line}")


def lines(title: str, url: str, text: str, a: int, b: int) -> None:
    print(f"\n== {title}\n{url}")
    for i, line in enumerate(text.splitlines()[a - 1:b], a):
        print(f"{i:4d}  {line}")


def quote(title: str, url: str, page: str, phrases: list[str], width: int = 260) -> None:
    text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", page)))
    print(f"\n== {title}\n{url}")
    for p in phrases:
        m = re.search(re.escape(p), text)
        print(f"[{p}] " + ("NOT FOUND" if not m else "..." + text[max(0, m.start() - 40):m.end() + width] + "..."))


def main() -> None:
    print("checked", datetime.date.today().isoformat())

    u = "https://raw.githubusercontent.com/rtk-ai/rtk/v1.2.1/LICENSE"
    head("RTK v1.2.1 LICENSE", u, get(u), 3)
    u = "https://raw.githubusercontent.com/rtk-ai/rtk/v1.2.1/engine/LICENSE"
    lines("RTK v1.2.1 engine/LICENSE (parameters and grant)", u, get(u), 1, 37)
    u = "https://raw.githubusercontent.com/rtk-ai/rtk/v1.2.1/docs/TELEMETRY.md"
    tel = get(u)
    lines("RTK v1.2.1 docs/TELEMETRY.md (consent default)", u, tel, 3, 3)
    lines("RTK v1.2.1 docs/TELEMETRY.md (RTK_TELEMETRY_DISABLED)", u, tel, 132, 134)

    u = "https://raw.githubusercontent.com/claudioemmanuel/squeez/v1.50.0/LICENSE"
    head("squeez v1.50.0 LICENSE", u, get(u), 3)

    u = "https://pypi.org/pypi/headroom-ai/0.45.0/json"
    info = json.loads(get(u))["info"]
    print(f"\n== headroom-ai 0.45.0 PyPI metadata\n{u}\nlicense_expression: {info.get('license_expression')}")

    u = "https://api.github.com/repos/sliday/tamp"
    repo = json.loads(get(u))
    print(f"\n== Tamp repository (default branch)\n{u}\nlicense: {repo.get('license')}\npushed_at: {repo.get('pushed_at')}")
    u = "https://api.github.com/repos/sliday/tamp/contents/"
    names = [x["name"] for x in json.loads(get(u))]
    print(f"{u}\ntop-level files named LICENSE*/COPYING*: "
          f"{[n for n in names if re.match(r'(?i)(licen[cs]e|copying)', n)]}")
    u = "https://raw.githubusercontent.com/sliday/tamp/main/package.json"
    pkg = json.loads(get(u))
    print(f"{u}\nname: {pkg.get('name')} version: {pkg.get('version')} license: {pkg.get('license')}\n"
          f"files (published package contents): {pkg.get('files')}")

    tamp_package(pkg)

    u = "https://raw.githubusercontent.com/jfrog/boost/main/LICENSE"
    head("JFrog Boost LICENSE (default branch)", u, get(u), 8)
    u = "https://boost.jfrog.com/preview-agreement"
    quote("JFrog Online Preview Agreement", u, get(u),
          ["7. Confidentiality", "(iii) Sublicense, assign, publish", "(viii) Copy, modify, or create derivative works",
           "benchmark"])
    u = "https://boost.jfrog.com/llms-full.txt"
    quote("JFrog Boost documentation (telemetry Q&A)", u, get(u),
          ["How does Boost handle command output and telemetry?", "Boost sends product telemetry to JFrog"])

    headroom_wheel()
    squeez_network_code()
    tokenjuice()


def get_bytes(url: str) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=300) as r:
        return r.read()


def tamp_package(pkg: dict) -> None:
    """The published npm package of the version named in package.json: integrity check, then every file in it."""
    import base64
    import hashlib
    import io
    import tarfile

    u = f"https://registry.npmjs.org/{pkg['name']}/{pkg['version']}"
    dist = json.loads(get(u))["dist"]
    data = get_bytes(dist["tarball"])
    algo, want = dist["integrity"].split("-", 1)
    got = base64.b64encode(hashlib.new(algo, data).digest()).decode()
    print(f"\n== Tamp published npm package\n{u}\ntarball: {dist['tarball']}\n"
          f"integrity {dist['integrity']}: {'matches' if got == want else 'MISMATCH ' + got}")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
        names = sorted(m.name for m in t.getmembers() if m.isfile())
    print(f"files in the tarball ({len(names)}):")
    for n in names:
        print(f"  {n}")
    print(f"files named LICENSE*/LICENCE*/COPYING*: "
          f"{[n for n in names if re.match(r'(?i)(licen[cs]e|copying)', n.rsplit('/', 1)[-1])]}")


def headroom_wheel() -> None:
    """The headroom-ai 0.45.0 manylinux x86_64 wheel pinned in requirements.txt: license files inside it."""
    import hashlib
    import io
    import zipfile
    from pathlib import Path

    req = (Path(__file__).resolve().parents[2] / "docker/tools/headroom/requirements.txt").read_text(encoding="utf-8")
    block = re.search(r"^headroom-ai==0\.45\.0 \\\n((?:\s+--hash=sha256:[0-9a-f]{64}(?: \\)?\n)+)", req, re.M)
    pinned = set(re.findall(r"sha256:([0-9a-f]{64})", block.group(1)))
    u = "https://pypi.org/pypi/headroom-ai/0.45.0/json"
    files = [f for f in json.loads(get(u))["urls"] if f["filename"].endswith("manylinux_2_28_x86_64.whl")]
    f = next(f for f in files if f["digests"]["sha256"] in pinned)
    data = get_bytes(f["url"])
    digest = hashlib.sha256(data).hexdigest()
    print(f"\n== headroom-ai 0.45.0 wheel (sha256 pinned in docker/tools/headroom/requirements.txt)\n{f['url']}\n"
          f"sha256 {digest}: {'pinned' if digest in pinned else 'NOT PINNED'}")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        lic = sorted(n for n in z.namelist() if "/licenses/" in n and ".dist-info/" in n)
        for n in lic:
            body = z.read(n)
            print(f"{n}  sha256 {hashlib.sha256(body).hexdigest()}")
            for i, line in enumerate(body.decode("utf-8").splitlines()[:3], 1):
                print(f"{i:4d}  {line}")


def squeez_network_code() -> None:
    """Lines of the squeez v1.50.0 source that can open network connections (basis of the telemetry inference)."""
    import hashlib
    import io
    import tarfile

    u = "https://codeload.github.com/claudioemmanuel/squeez/tar.gz/refs/tags/v1.50.0"
    data = get_bytes(u)
    print(f"\n== squeez v1.50.0 source: possible network code\n{u}\nsha256 {hashlib.sha256(data).hexdigest()}")
    pat = re.compile(r"std::net|TcpStream|UdpSocket|reqwest|ureq|hyper|helper\(\"curl\"\)|\"wget\"|\bfn curl\b")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
        members = sorted((m for m in t.getmembers() if m.isfile()), key=lambda m: m.name)
        for m in members:
            name = m.name.split("/", 1)[1]
            if name == "Cargo.toml":
                text = t.extractfile(m).read().decode("utf-8")
                deps = re.findall(r"^\[(?:target\.[^\]]+\.)?dependencies\]\n((?:[^\[\n].*\n|\n)*)", text, re.M)
                print(f"Cargo.toml dependency sections: {[d.strip() for d in deps]}")
            if not name.endswith(".rs") or "/tests/" in f"/{name}" or name.startswith("bench/"):
                continue
            for i, line in enumerate(t.extractfile(m).read().decode("utf-8", "replace").splitlines(), 1):
                if pat.search(line):
                    print(f"  {name}:{i}: {line.strip()[:140]}")


TOKENJUICE = "0.11.2"


def tokenjuice() -> None:
    """tokenjuice v0.11.2: license at the tag, the README install and statistics lines, and the npm package that the
    README's install command fetches (integrity, license file, install scripts, dependencies, Node modules imported,
    code that could open network connections)."""
    import base64
    import hashlib
    import io
    import tarfile

    tag = f"https://raw.githubusercontent.com/vincentkoc/tokenjuice/v{TOKENJUICE}"
    head(f"tokenjuice v{TOKENJUICE} LICENSE", f"{tag}/LICENSE", get(f"{tag}/LICENSE"), 3)
    readme = get(f"{tag}/README.md").splitlines()
    print(f"\n== tokenjuice v{TOKENJUICE} README.md: install section and statistics setting\n{tag}/README.md")
    start = readme.index("## install")
    end = next(i for i in range(start + 1, len(readme)) if readme[i].startswith("## "))
    for i in range(start, end):
        print(f"{i + 1:4d}  {readme[i]}")
    for i, line in enumerate(readme, 1):
        if ("TOKENJUICE_STATS" in line or "Raw artifact storage" in line or "tokenjuice install claude-code" in line
                or "Pre-tool wrapping** rewrites" in line):
            print(f"{i:4d}  {line}")
    spec = get(f"{tag}/docs/spec.md").splitlines()
    print(f"\n== tokenjuice v{TOKENJUICE} docs/spec.md: lines naming the Claude Code install and the stats setting\n"
          f"{tag}/docs/spec.md")
    for i, line in enumerate(spec, 1):
        if "claude-code" in line or "TOKENJUICE_STATS" in line or line.startswith("## install"):
            print(f"{i:4d}  {line}")

    u = f"https://registry.npmjs.org/tokenjuice/{TOKENJUICE}"
    meta = json.loads(get(u))
    dist = meta["dist"]
    data = get_bytes(dist["tarball"])
    algo, want = dist["integrity"].split("-", 1)
    got = base64.b64encode(hashlib.new(algo, data).digest()).decode()
    scripts = {k: v for k, v in (meta.get("scripts") or {}).items() if "install" in k}
    print(f"\n== tokenjuice {TOKENJUICE} npm package (what `npm install -g tokenjuice` installs)\n{u}\n"
          f"tarball: {dist['tarball']}\nintegrity {dist['integrity']}: {'matches' if got == want else 'MISMATCH ' + got}\n"
          f"license: {meta.get('license')}  dependencies: {meta.get('dependencies')}  "
          f"install scripts: {scripts or None}  engines: {meta.get('engines')}")
    net = re.compile(r"""node:(?:https?|http2|net|dgram|tls|dns)\b|require\(["'](?:https?|http2|net|dgram|tls|dns)["']\)"""
                     r"""|\bfetch\(|XMLHttpRequest|WebSocket|undici|\burllib\b|\brequests\b|http\.client|\bsocket\b""")
    modules: set[str] = set()
    pymods: set[str] = set()
    hits = []
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
        files = sorted((m for m in t.getmembers() if m.isfile()), key=lambda m: m.name)
        names = [m.name for m in files]
        for m in files:
            if not m.name.endswith((".js", ".mjs", ".cjs", ".py")):
                continue
            text = t.extractfile(m).read().decode("utf-8", "replace")
            # every module specifier of a static import, side-effect import, dynamic import or require, with or without
            # the node: prefix; relative paths are the package's own files and are left out
            if m.name.endswith(".py"):
                pymods.update(re.findall(r"^\s*(?:from|import)\s+([\w.]+)", text, re.M))
                continue
            for spec_ in re.findall(r"""(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\s*\(\s*)["']([^"'\s]+)["']""", text):
                if not spec_.startswith((".", "/")):
                    modules.add(spec_)
            for i, line in enumerate(text.splitlines(), 1):
                if net.search(line):
                    hits.append(f"  {m.name}:{i}: {line.strip()[:140]}")
    print(f"files in the tarball: {len(names)}; license files: "
          f"{[n for n in names if re.match(r'(?i)(licen[cs]e|copying)', n.rsplit('/', 1)[-1])]}")
    print(f"non-relative module specifiers in static imports, dynamic imports and require calls of its .js/.mjs/.cjs "
          f"files (with or without the node: prefix): {sorted(modules)}")
    print(f"modules imported by its .py files (from/import statements): {sorted(pymods)}")
    print(f"lines in .js/.mjs/.cjs/.py files matching network APIs ({net.pattern}): {len(hits)}")
    for h in hits:
        print(h)


if __name__ == "__main__":
    import contextlib
    import io
    import sys

    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        main()
    sys.stdout.write(EMAIL_RE.sub("<EMAIL>", buf.getvalue()))
