"""Fact extractors for `command` samples.

Principle: never parse the verbose output. Facts come from a structured side channel of the same command (JSON report,
NUL-separated list, machine-readable one-line format) or from values the recipe declares. For every extractor the collector re-checks that the fact is really in the output.

Extractor types (`type` of a recipe `facts:` entry)
- pip-report:  JSON from `pip install --report <path>` -> installed packages "name-version"
- lines:       entries of a helper command's output (lines or NUL-separated) matching the select regex -> paths, matching lines etc.
- eslint-json: `eslint --format json` -> rule id, start of message, file path relative to the repo
- tsc:         machine lines of `tsc --pretty false`, `file(line,col): error TSxxxx: message` -> location, error code, start of message
- npm-ls-json: `npm ls --json` -> top-level dependencies "name@version"
- declared:    values written in the recipe (e.g. an error summary sentence). Collection stops if they are not in the output.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Callable

from .facts import ERROR_PREFIX_CHARS, Fact

Runner = Callable[[list[str]], bytes]  # runs a helper command and returns stdout (no network)

TSC_LINE = re.compile(r"^(?P<file>[^\s(][^(]*)\((?P<line>\d+),(?P<col>\d+)\): error (?P<code>TS\d+): (?P<msg>.*)$")


def _prefix(text: str) -> str:
    first = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    return first[:ERROR_PREFIX_CHARS].rstrip()


class _Acc:
    def __init__(self) -> None:
        self.facts: list[Fact] = []
        self.seen: set[tuple[str, str]] = set()

    def add(self, kind: str, value: str, match: str = "substring", required: bool = True) -> None:
        value = (value or "").strip()
        if value and (kind, value) not in self.seen:
            self.seen.add((kind, value))
            self.facts.append(Fact(f"{kind}-{len(self.facts):03d}", kind, value, match, required))


def extract(specs: list[dict], *, run: Runner, resolve: Callable[[str], str], repo: Path) -> list[Fact]:
    acc = _Acc()
    for spec in specs:
        t = spec["type"]
        limit = int(spec.get("limit", 1000))
        before = len(acc.facts)
        if t == "pip-report":
            data = json.loads(Path(resolve(spec["path"])).read_text(encoding="utf-8"))
            for item in data.get("install", []):
                md = item.get("metadata", {})
                acc.add("package", f"{md.get('name')}-{md.get('version')}", match="package")
        elif t == "lines":
            raw = run([resolve(a) for a in spec["run"]]).decode("utf-8", errors="replace")
            items = raw.split("\0") if spec.get("sep") == "nul" else raw.splitlines()
            sel = re.compile(spec.get("select", ".*"))
            cap = re.compile(spec["capture"]) if spec.get("capture") else None
            for it in items:
                it = it.strip()
                if it and sel.search(it):
                    if cap is not None:  # e.g. only "path:line" from a grep line
                        m = cap.search(it)
                        if not m:
                            continue
                        it = m.group(1)
                    acc.add(spec.get("kind", "item"), it)
                    if len(acc.facts) - before >= limit:
                        break
        elif t == "eslint-json":
            raw = run([resolve(a) for a in spec["run"]]).decode("utf-8", errors="replace")
            for f in json.loads(raw or "[]"):
                rel = Path(f["filePath"]).resolve()
                try:
                    rel_s = rel.relative_to(repo.resolve()).as_posix()
                except ValueError:
                    rel_s = rel.as_posix()
                if f.get("messages"):
                    acc.add("file", rel_s)
                for m in f.get("messages", []):
                    if m.get("ruleId"):
                        acc.add("rule", m["ruleId"])
                    # eslint's default formatter (stylish) prints messages without the trailing period (only a final '.', not after a space)
                    acc.add("error", re.sub(r"([^ ])\.$", r"\1", _prefix(m.get("message", ""))))
                if len(acc.facts) - before >= limit:
                    break
        elif t == "tsc":
            raw = run([resolve(a) for a in spec["run"]]).decode("utf-8", errors="replace")
            for line in raw.splitlines():
                m = TSC_LINE.match(line.strip())
                if m:
                    acc.add("location", f"{m['file']}({m['line']},{m['col']})")
                    acc.add("error_code", m["code"])
                    acc.add("error", _prefix(m["msg"]))
                    if len(acc.facts) - before >= limit:
                        break
        elif t == "npm-ls-json":
            raw = run([resolve(a) for a in spec["run"]]).decode("utf-8", errors="replace")
            data = json.loads(raw or "{}")
            for name, info in sorted((data.get("dependencies") or {}).items()):
                if info.get("version"):
                    acc.add("package", f"{name}@{info['version']}")
                    if len(acc.facts) - before >= limit:
                        break
        elif t == "npm-installed":
            # node_modules/.package-lock.json left by `npm ci`: number of installed packages and deprecated flags
            lock = json.loads((repo / "node_modules" / ".package-lock.json").read_text(encoding="utf-8"))
            pkgs = {k: v for k, v in lock.get("packages", {}).items() if k}
            acc.add("summary", f"added {len(pkgs)} packages")
            for key, info in sorted(pkgs.items()):
                if info.get("deprecated") and info.get("version"):
                    name = key.split("node_modules/")[-1]
                    acc.add("deprecated", f"{name}@{info['version']}")
                    if len(acc.facts) - before >= limit:
                        break
        elif t == "declared":
            for v in spec["values"]:
                v = v if isinstance(v, dict) else {"value": v}
                acc.add(v.get("kind", "declared"), v["value"], v.get("match", "substring"),
                        v.get("required", True))
        else:
            raise ValueError(f"unknown fact extractor {t!r}")
    return acc.facts
