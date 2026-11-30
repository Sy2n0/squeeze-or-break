"""pytest plugin: write structured information about failed tests as JSON (the side channel for facts).

The verbose text is not parsed; the structured information pytest has in the same run (nodeid, reprcrash) is used as-is.
Usage: python -m pytest -p squeeze_or_break.corpus.pytest_facts ...  (SOB_PYTEST_FACTS=<output path>)
"""

from __future__ import annotations

import json
import os

_failures: list[dict] = []


def pytest_runtest_logreport(report):  # noqa: D401 - pytest hook
    if not report.failed:
        return
    crash = getattr(report.longrepr, "reprcrash", None)
    lines = str(report.longrepr).strip().splitlines()
    # subtests share the nodeid, so their label is kept separately (the [label] part of the output)
    ctx = getattr(report, "context", None)
    subtest = getattr(ctx, "msg", None) if ctx is not None else None
    _failures.append(
        {
            "nodeid": report.nodeid,
            "subtest": str(subtest) if subtest else None,
            "when": report.when,
            "message": getattr(crash, "message", None) or (lines[-1] if lines else ""),
            "path": getattr(crash, "path", None),
            "lineno": getattr(crash, "lineno", None),
            # every location in the traceback (to use the last location inside the repo even if the exception came from the stdlib)
            "locations": _locations(report.longrepr),
        }
    )


def _locations(longrepr) -> list[list]:
    out = []
    tb = getattr(longrepr, "reprtraceback", None)
    for entry in getattr(tb, "reprentries", None) or []:
        loc = getattr(entry, "reprfileloc", None)
        if loc is not None and getattr(loc, "path", None) and getattr(loc, "lineno", None):
            out.append([str(loc.path), int(loc.lineno)])
    return out


def pytest_sessionfinish(session, exitstatus):
    path = os.environ.get("SOB_PYTEST_FACTS")
    if not path:
        return
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"failures": _failures, "exitstatus": int(exitstatus),
                   "rootdir": str(session.config.rootpath)}, f, ensure_ascii=False)
