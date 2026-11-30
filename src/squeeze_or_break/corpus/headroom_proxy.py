"""Measure Headroom (a proxy tool) with the snapshot method. No real API is called.

Flow (a new proxy and a new state folder for every compression)
1. Start a fake Anthropic upstream (127.0.0.1) inside this process.
2. Start `headroom proxy --anthropic-api-url <fake upstream>`. Settings are the official defaults (savings profile `coding`,
   mode `cache`). Only network and telemetry are switched off (HEADROOM_OFFLINE=1 etc., see the image ENV).
3. Send the proxy the Messages request an agent sends right after running a command:
   user instruction -> assistant Bash tool_use (the recipe command) -> user tool_result (the sample output verbatim).
4. The text of that tool_result in the request the proxy forwards upstream is the compressed output.
5. Recovery: if the compressed output has `hash=<id>` markers, the fake upstream answers like a model, calling
   `headroom_retrieve`. The proxy resolves the call and sends a follow-up request with the original; that tool_result counts as recovered.

The measurement container runs with --network none; the proxy uses only models pre-fetched into the image (HEADROOM_OFFLINE=1, HF_HUB_OFFLINE=1).
"""

from __future__ import annotations

import gzip
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .collect import Sample
from .compressors import COMPRESSORS, Compressed, Compressor

HEADROOM = os.environ.get("SOB_HEADROOM_BIN", "/opt/headroom/bin/headroom")
HEADROOM_PY = str(Path(HEADROOM).with_name("python"))
MODEL = "claude-sonnet-5-5"
TOOL_ID = "toolu_sob_command_1"
FAKE_KEY = "sob-fake-key-not-a-secret"  # only the fake upstream receives it; not a real key
BASH_TOOL = {"name": "Bash", "description": "Run a shell command and return its output.",
             "input_schema": {"type": "object", "properties": {"command": {"type": "string"}},
                              "required": ["command"]}}
HASH_RE = re.compile(r"hash=([0-9a-f]{6,64})")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _decode(body: bytes, enc: str) -> bytes:
    enc = (enc or "").lower()
    if enc == "gzip":
        return gzip.decompress(body)
    if enc == "deflate":
        return zlib.decompress(body)
    if enc in ("", "identity"):
        return body
    raise ValueError(f"unsupported request Content-Encoding {enc!r}")


def tool_result_text(block: dict) -> str:
    c = block.get("content")
    if isinstance(c, str):
        return c
    return "\n".join(x.get("text", "") for x in c or [] if isinstance(x, dict) and x.get("type") == "text")


def find_tool_results(body: dict, ids: set[str] | None = None) -> list[tuple[str, str]]:
    out = []
    for m in body.get("messages", []):
        if m.get("role") != "user" or not isinstance(m.get("content"), list):
            continue
        for b in m["content"]:
            if isinstance(b, dict) and b.get("type") == "tool_result" and (ids is None or b.get("tool_use_id") in ids):
                out.append((b.get("tool_use_id"), tool_result_text(b)))
    return out


class FakeUpstream:
    """Fake Anthropic API. Records every request and calls headroom_retrieve if the first request has recovery markers."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.retrieve_ids: dict[str, str] = {}  # tool_use id -> hash
        up = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):  # quiet
                pass

            def do_POST(self):
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                body = json.loads(_decode(raw, self.headers.get("Content-Encoding", "")))
                up.requests.append({"path": self.path, "body": body})
                if not self.path.split("?")[0].endswith("/v1/messages"):
                    return self._send(404, {"type": "error", "error": {"type": "not_found_error", "message": self.path}})
                self._send(200, up.reply(body))

            def _send(self, code, obj):
                data = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def reply(self, body: dict) -> dict:
        msg = {"id": f"msg_sob_{len(self.requests)}", "type": "message", "role": "assistant", "model": body.get("model"),
               "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1}}
        first = [t for i, t in find_tool_results(body, {TOOL_ID})]
        if len(self.requests) == 1 and first:
            hashes = list(dict.fromkeys(HASH_RE.findall(first[0])))
            tool = next((t for t in body.get("tools", []) if t.get("name") == "headroom_retrieve"), None)
            if hashes and tool is not None:
                param = (tool.get("input_schema", {}).get("required") or ["hash"])[0]
                content = []
                for n, h in enumerate(hashes):
                    tid = f"toolu_sob_retrieve_{n}"
                    self.retrieve_ids[tid] = h
                    content.append({"type": "tool_use", "id": tid, "name": "headroom_retrieve", "input": {param: h}})
                return {**msg, "content": content, "stop_reason": "tool_use"}
        return {**msg, "content": [{"type": "text", "text": "ok"}], "stop_reason": "end_turn"}

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def build_request(sample: Sample) -> dict:
    cmd = shlex.join(sample.meta.get("command") or [sample.sample_id])
    return {
        "model": MODEL, "max_tokens": 1024, "tools": [BASH_TOOL],
        "messages": [
            {"role": "user", "content": "Run the command and tell me what is wrong."},
            {"role": "assistant", "content": [{"type": "tool_use", "id": TOOL_ID, "name": "Bash",
                                               "input": {"command": cmd}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": TOOL_ID, "content": sample.output}]},
        ],
    }


class HeadroomCompressor(Compressor):
    """Headroom (https://github.com/headroomlabs-ai/headroom, Apache-2.0). Image: docker/tools/headroom."""

    name = "headroom"
    method = "snapshot"
    image = "headroom"
    notes = ("measured as a proxy on one request whose newest turn is the command output (default `coding` "
             "profile, `cache` mode); a fresh proxy and state directory per sample, so cross-turn features are not "
             "exercised. Only the text that replaces the tool output is counted; tool definitions the proxy adds "
             "to the request (e.g. `headroom_retrieve`) are not.")
    startup_timeout = float(os.environ.get("SOB_HEADROOM_STARTUP_S", "180"))

    def version(self) -> str:
        p = subprocess.run([HEADROOM_PY, "-c", "import importlib.metadata as m; print(m.version('headroom-ai'))"],
                           capture_output=True, text=True)
        return f"headroom-ai {p.stdout.strip()}" if p.returncode == 0 else "unknown"

    def proxy_env(self, state: Path) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "TZ") or k.startswith(
            ("HEADROOM_", "HF_", "DO_NOT_TRACK", "ORT_", "TIKTOKEN_"))}
        env.update({"HOME": str(state), "HEADROOM_CONFIG_DIR": str(state / "config"),
                    "HEADROOM_WORKSPACE_DIR": str(state / "workspace"), "TZ": "UTC", "PYTHONHASHSEED": "0"})
        if os.environ.get("SOB_HEADROOM_ONLINE") != "1":  # network allowed only for model discovery
            env.update({"HEADROOM_OFFLINE": "1", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"})
        return env

    def compress(self, sample: Sample) -> Compressed:
        state = Path(tempfile.mkdtemp(prefix="sob-headroom-state-"))
        up = FakeUpstream()
        port = _free_port()
        log = open(state / "proxy.log", "wb")
        proc = subprocess.Popen([HEADROOM, "proxy", "--host", "127.0.0.1", "--port", str(port),
                                 "--anthropic-api-url", up.url], env=self.proxy_env(state), stdout=log,
                                stderr=subprocess.STDOUT, cwd=state)
        try:
            self._wait_healthy(port, proc)
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/v1/messages", data=json.dumps(build_request(sample)).encode(),
                headers={"content-type": "application/json", "x-api-key": FAKE_KEY,
                         "anthropic-version": "2023-06-01"}, method="POST")
            with urllib.request.urlopen(req, timeout=600) as r:
                r.read()
            msgs = [x for x in up.requests if x["path"].split("?")[0].endswith("/v1/messages")]
            if not msgs:
                return Compressed("", error="proxy forwarded no /v1/messages request")
            got = find_tool_results(msgs[0]["body"], {TOOL_ID})
            if len(got) != 1:
                return Compressed("", error=f"expected one forwarded tool_result, found {len(got)}")
            text = got[0][1]
            recovered = [t for b in msgs[1:] for _, t in find_tool_results(b["body"], set(up.retrieve_ids))]
            pointers = [f"headroom_retrieve hash={h}" for h in up.retrieve_ids.values()]
            # fail-closed: when optimization fails the proxy forwards the original unchanged. Record that as an error, not "0% compression"
            # (e.g. a file needed offline is missing). It is a problem of the measurement setup, not a result of the tool.
            failed = [l for l in (state / "proxy.log").read_text("utf-8", "replace").splitlines()
                      if "Optimization failed" in l]
            if failed:
                return Compressed("", error="headroom optimization failed: " + failed[0][-400:])
            return Compressed(text, recovered=recovered, pointers=pointers, command="headroom proxy (snapshot)")
        except Exception as e:  # noqa: BLE001 - recorded as an error in the measurement row
            tail = (state / "proxy.log").read_bytes()[-1500:].decode("utf-8", "replace")
            return Compressed("", error=f"headroom: {type(e).__name__}: {e} | log: {tail}")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
            log.close()
            up.close()
            if os.environ.get("SOB_HEADROOM_KEEP_LOG"):
                dest = Path(os.environ["SOB_HEADROOM_KEEP_LOG"]) / f"{sample.sample_id}.log"
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(state / "proxy.log", dest)
            shutil.rmtree(state, ignore_errors=True)

    def _wait_healthy(self, port: int, proc: subprocess.Popen) -> None:
        """Wait until the proxy is up **and the Kompress model is ready**.

        Headroom loads Kompress in the background after startup and passes requests through uncompressed until then
        (log: "requests pass through uncompressed until it is ready"). To measure a long-running proxy, wait until
        checks.kompress.ready in /health is true. If it never gets ready (e.g. model missing offline), do not measure
        a degraded proxy; record an error instead (fail-closed).
        """
        deadline = time.monotonic() + self.startup_timeout
        last = None
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"proxy exited with {proc.returncode} during startup")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2) as r:
                    health = json.loads(r.read())
                last = health.get("checks", {}).get("kompress", {})
                if health.get("ready") and (last.get("ready") or last.get("enabled") is False):
                    return
            except (OSError, ValueError):
                pass
            time.sleep(0.25)
        raise TimeoutError(f"proxy not ready (kompress: {last})")


COMPRESSORS[HeadroomCompressor.name] = HeadroomCompressor
