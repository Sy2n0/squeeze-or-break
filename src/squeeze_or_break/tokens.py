"""Anthropic 토큰 카운팅 API 클라이언트.

https://platform.claude.com/docs/en/build-with-claude/token-counting
- "Token counting is free to use but subject to requests per minute rate limits"
- 결과는 문서 표현대로 estimate이며 모델(토크나이저)마다 다르다. 그래서 기준 모델을 하나로 고정한다.
- 잔액 0에서 동작하는지는 문서에 없으므로 `sob tokens check`로 직접 확인한다.

키는 ANTHROPIC_API_KEY 환경변수로만 받고, 출력·로그에 절대 쓰지 않는다.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass

from .results import mask_secrets

DEFAULT_BASE_URL = "https://api.anthropic.com"
API_VERSION = "2026-10-21"  # 토큰 카운팅 문서 예시의 anthropic-version
DEFAULT_COUNT_MODEL = "claude-sonnet-5-5"


@dataclass
class CountResult:
    ok: bool
    status: int | None
    input_tokens: int | None = None
    error_type: str | None = None
    error_message: str | None = None
    request_id: str | None = None


def count_tokens(
    messages: list[dict],
    *,
    model: str = DEFAULT_COUNT_MODEL,
    api_key: str | None = None,
    base_url: str = DEFAULT_BASE_URL,
    timeout: float = 30.0,
) -> CountResult:
    key = api_key if api_key is not None else os.environ.get("ANTHROPIC_API_KEY", "")
    if not key:
        return CountResult(False, None, error_type="missing_api_key",
                           error_message="ANTHROPIC_API_KEY is not set")
    body = json.dumps({"model": model, "messages": messages}).encode("utf-8")
    req = urllib.request.Request(
        base_url.rstrip("/") + "/v1/messages/count_tokens",
        data=body,
        method="POST",
        headers={"x-api-key": key, "anthropic-version": API_VERSION,
                 "content-type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return CountResult(True, resp.status, input_tokens=int(data["input_tokens"]),
                               request_id=resp.headers.get("request-id"))
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            err = json.loads(raw).get("error", {})
        except ValueError:
            err = {"type": "non_json_error", "message": raw[:300]}
        return CountResult(False, e.code, error_type=err.get("type"),
                           error_message=mask_secrets(str(err.get("message", ""))[:500],
                                                      {"ANTHROPIC_API_KEY": key}),
                           request_id=e.headers.get("request-id"))
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        return CountResult(False, None, error_type="network_error", error_message=str(e)[:300])


def explain(r: CountResult) -> str:
    """사람이 읽을 판정. 오류 원문은 그대로 보여 주되 키는 마스킹된 상태다."""
    if r.ok:
        return "OK: token counting works with this key."
    if r.error_type == "missing_api_key":
        return "ANTHROPIC_API_KEY is not set. Create a key in the Claude Console and export it."
    if r.status == 401:
        return "Authentication failed: the key is invalid or revoked."
    if r.status == 403:
        return "Permission denied for this key/organization."
    if r.status == 429:
        return "Rate limited. Token counting has its own RPM limit; retry later."
    msg = (r.error_message or "").lower()
    if r.status == 400 and ("credit" in msg or "balance" in msg or "billing" in msg):
        return ("Rejected because of billing/credit balance: token counting does NOT work at $0 "
                "for this account. Fallback: offline counts (bytes + approximate tokenizer).")
    if r.error_type == "network_error":
        return "Network error: could not reach the API."
    return "Token counting failed; see status and error above."
