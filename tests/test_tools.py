"""M4 tool adapters: fake upstream and recovery flow of the proxy tool (Headroom), tool registry, Docker integration (when tool images exist)."""

import json
import os
import shutil
import subprocess
import urllib.request
from pathlib import Path

import pytest

from squeeze_or_break.corpus import load_corpus
from squeeze_or_break.corpus.compressors import COMPRESSORS, get_compressor
from squeeze_or_break.corpus.headroom_proxy import (TOOL_ID, FakeUpstream, build_request, find_tool_results)

ROOT = Path(__file__).resolve().parents[1]


def _post(url, body):
    req = urllib.request.Request(url + "/v1/messages", data=json.dumps(body).encode(),
                                 headers={"content-type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read())


def test_all_m4_tools_are_registered_with_their_images():
    assert {"identity", "rtk", "squeez", "headroom", "tokenjuice"} <= set(COMPRESSORS)
    assert {n: COMPRESSORS[n].image for n in ("rtk", "squeez", "headroom", "tokenjuice")} == {
        "rtk": "rtk", "squeez": "squeez", "headroom": "headroom", "tokenjuice": "tokenjuice"}
    assert COMPRESSORS["headroom"].method == "snapshot" and COMPRESSORS["rtk"].method == "fixture"


def test_request_puts_sample_verbatim_in_the_newest_tool_result():
    s = next(x for x in load_corpus(ROOT / "corpus/samples") if x.sample_id == "tomli-pytest-unicode-escape")
    req = build_request(s)
    assert req["messages"][1]["content"][0]["input"]["command"].startswith("python -m pytest")
    assert find_tool_results(req, {TOOL_ID}) == [(TOOL_ID, s.output)]


def test_fake_upstream_calls_retrieve_only_when_a_marker_and_the_tool_exist():
    up = FakeUpstream()
    try:
        retrieve = {"name": "headroom_retrieve", "input_schema": {"type": "object", "required": ["hash"]}}
        body = {"model": "m", "tools": [retrieve], "messages": [{"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": TOOL_ID, "content": "short [Retrieve more: hash=abc1234]"}]}]}
        r = _post(up.url, body)
        assert r["stop_reason"] == "tool_use"
        assert [b["input"] for b in r["content"]] == [{"hash": "abc1234"}]
        # the follow-up request in which the proxy put the original ends normally
        follow = {"model": "m", "messages": [{"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": r["content"][0]["id"], "content": [{"type": "text", "text": "FULL"}]}]}]}
        assert _post(up.url, follow)["stop_reason"] == "end_turn"
        assert find_tool_results(up.requests[1]["body"], set(up.retrieve_ids)) == [(r["content"][0]["id"], "FULL")]
    finally:
        up.close()
    up = FakeUpstream()
    try:  # without a marker, or without the injected retrieve tool, nothing is called
        body = {"model": "m", "messages": [{"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": TOOL_ID, "content": "hash=abc1234 but no tool"}]}]}
        assert _post(up.url, body)["stop_reason"] == "end_turn" and up.retrieve_ids == {}
    finally:
        up.close()


def test_headroom_optimization_failure_is_an_error_not_zero_compression(tmp_path, monkeypatch):
    """If the proxy fails to optimize and passes the original through, it is recorded as an error, not 0% compression (fail-closed)."""
    fake = tmp_path / "headroom"
    fake.write_text("#!/bin/sh\n", encoding="utf-8")
    from squeeze_or_break.corpus import headroom_proxy as hp

    class Proc:
        returncode = None

        def poll(self):
            return None

        def terminate(self):
            pass

        def wait(self, timeout=None):
            return 0

    def popen(args, env, stdout, stderr, cwd):
        stdout.write(b"WARNING - [hr_1] Optimization failed: ConnectionError at tiktoken_counter.py\n")
        stdout.flush()
        port = int(args[args.index("--port") + 1])
        upstream = args[args.index("--anthropic-api-url") + 1]
        monkeypatch.setattr(hp.HeadroomCompressor, "_wait_healthy", lambda self, p, proc: None)
        # a small server that forwards requests to the fake upstream instead of the proxy
        from http.server import BaseHTTPRequestHandler, HTTPServer
        import threading

        class Fwd(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                data = self.rfile.read(int(self.headers["Content-Length"]))
                req = urllib.request.Request(upstream + self.path, data=data,
                                             headers={"content-type": "application/json"}, method="POST")
                out = urllib.request.urlopen(req).read()
                self.send_response(200)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        srv = HTTPServer(("127.0.0.1", port), Fwd)
        threading.Thread(target=srv.handle_request, daemon=True).start()
        return Proc()

    monkeypatch.setattr(hp.subprocess, "Popen", popen)
    s = next(x for x in load_corpus(ROOT / "corpus/samples") if x.sample_id == "pip-install-sphinx")
    out = hp.HeadroomCompressor().compress(s)
    assert out.text == "" and out.error and "optimization failed" in out.error


# --- Docker integration: one sample inside the tool image (skipped if the image is missing) ---------------------------------

DOCKER = os.environ.get("SOB_DOCKER") or shutil.which("docker")
needs_docker = pytest.mark.skipif(not DOCKER, reason="docker not available")

PEEK = """
import json, sys
from pathlib import Path
from squeeze_or_break.corpus import load_corpus
from squeeze_or_break.corpus.compressors import get_compressor
from squeeze_or_break.corpus.facts import preservation
tool = get_compressor(sys.argv[1])
s = next(x for x in load_corpus(Path("corpus/samples")) if x.sample_id == sys.argv[2])
outs = [tool.compress(s) for _ in range(2)]
base = outs[0].baseline or s
print(json.dumps({"same": outs[0].text == outs[1].text, "err": outs[0].error, "before": len(base.output),
                  "after": len(outs[0].text), "cmd": outs[0].command,
                  "recoverable": preservation(base.facts, [outs[0].text, *outs[0].recovered]).rate}))
"""


def _run_in_tool_image(tool, sample):
    from squeeze_or_break import containers as C

    d = C.docker_bin()
    spec = C.TOOLS[COMPRESSORS[tool].image]
    tag = C.local_tag(spec, ROOT)
    if C._inspect(d, tag) is None:
        pytest.skip(f"{tag} not built (sob docker build {COMPRESSORS[tool].image})")
    info = {"name": spec.name, "ref": tag}
    args = C.run_args(d, tag, ROOT, ["python", "-c", PEEK, tool, sample], image_info=info, network="none")
    p = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", timeout=900)
    assert p.returncode == 0, p.stderr[-2000:]
    return json.loads(p.stdout.strip().splitlines()[-1])


@needs_docker
@pytest.mark.parametrize("tool,sample", [("rtk", "flask-git-log"), ("squeez", "flask-grep-defs"),
                                         ("headroom", "commander-npm-ls"), ("tokenjuice", "flask-grep-defs")])
def test_tool_runs_offline_in_its_image_deterministically(tool, sample):
    r = _run_in_tool_image(tool, sample)
    assert r["err"] is None and r["same"], r
    assert r["after"] < r["before"], r  # these samples really shrink (confirms the tool works)
    if tool in ("rtk", "squeez", "tokenjuice"):
        assert r["cmd"] and not r["cmd"].startswith("(passthrough)"), r  # the hook really rewrote the command
