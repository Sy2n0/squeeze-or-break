"""Token counting client and `sob tokens check`. Uses a fake server instead of the real API."""

import json

import pytest
from typer.testing import CliRunner

from fakes import FakeUpstream, ScriptedResponse
from squeeze_or_break.cli import app
from squeeze_or_break.tokens import count_tokens

KEY = "sk-ant-api03-TOKENS_TEST_FAKE_0123456789"
runner = CliRunner()


def responder(status, body):
    def h(req):
        return ScriptedResponse(status=status, reason="X",
                                headers=[("Content-Type", "application/json"), ("request-id", "req_tok")],
                                chunks=[json.dumps(body).encode()], chunked=False)
    return h


def test_count_tokens_request_shape():
    with FakeUpstream(responder(200, {"input_tokens": 11})) as up:
        r = count_tokens([{"role": "user", "content": "hi"}], api_key=KEY, base_url=up.url)
    assert r.ok and r.input_tokens == 11 and r.request_id == "req_tok"
    q = up.received[0]
    assert (q.method, q.target) == ("POST", "/v1/messages/count_tokens")
    assert q.header("x-api-key") == KEY and q.header("anthropic-version") == "2026-10-21"
    assert json.loads(q.body) == {"model": "claude-sonnet-5-5",
                                  "messages": [{"role": "user", "content": "hi"}]}


@pytest.mark.parametrize(
    "status,body,expect_exit,expect_text",
    [
        (200, {"input_tokens": 9}, 0, "OK: token counting works"),
        (400, {"type": "error", "error": {"type": "invalid_request_error",
                                          "message": "Your credit balance is too low"}}, 1,
         "does NOT work at $0"),
        (401, {"type": "error", "error": {"type": "authentication_error",
                                          "message": "invalid x-api-key"}}, 1, "Authentication failed"),
        (429, {"type": "error", "error": {"type": "rate_limit_error", "message": "slow"}}, 1,
         "Rate limited"),
    ],
)
def test_tokens_check_cli(monkeypatch, status, body, expect_exit, expect_text):
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    with FakeUpstream(responder(status, body)) as up:
        r = runner.invoke(app, ["tokens", "check", "--base-url", up.url])
    assert r.exit_code == expect_exit, r.output
    assert expect_text in r.output
    assert KEY not in r.output


def test_error_message_echoing_key_is_masked(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", KEY)
    body = {"type": "error", "error": {"type": "authentication_error", "message": f"bad key {KEY}"}}
    with FakeUpstream(responder(401, body)) as up:
        r = runner.invoke(app, ["tokens", "check", "--base-url", up.url])
    assert KEY not in r.output


def test_tokens_check_without_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    r = runner.invoke(app, ["tokens", "check"])
    assert r.exit_code == 1 and "ANTHROPIC_API_KEY is not set" in r.output
