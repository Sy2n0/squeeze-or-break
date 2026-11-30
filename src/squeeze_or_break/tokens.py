"""Client for the Anthropic token counting API.

https://platform.claude.com/docs/en/build-with-claude/token-counting
- "Token counting is free to use but subject to requests per minute rate limits"
- Results are an estimate, as the docs put it, and differ per model (tokenizer). So one reference model is pinned.
- The docs do not say whether it works at a zero balance, so `sob tokens check` checks it directly.

The key comes only from the ANTHROPIC_API_KEY environment variable and is never written to output or logs.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass

from .results import mask_secrets

DEFAULT_BASE_URL = "https://api.anthropic.com"
API_VERSION = "2026-10-21"  # anthropic-version in the token counting docs' examples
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
    """Human-readable verdict. The error text is shown as-is, with the key masked."""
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
