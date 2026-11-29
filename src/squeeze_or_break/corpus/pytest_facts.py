"""pytest 플러그인: 실패한 테스트의 구조화 정보를 JSON으로 남긴다 (정답 추출용 부수 채널).

장황한 텍스트를 파싱하지 않고, 같은 실행에서 pytest가 가진 구조화 정보(nodeid, reprcrash)를 그대로 쓴다.
사용: python -m pytest -p squeeze_or_break.corpus.pytest_facts ...  (SOB_PYTEST_FACTS=<출력 경로>)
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
    # 하위 테스트(subTest)는 nodeid가 같으므로 구분 라벨을 따로 남긴다 (출력의 [label] 부분)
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
            # 트레이스백의 모든 위치 (예외가 표준 라이브러리에서 났어도 레포 안의 마지막 위치를 쓰기 위해)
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
