"""glm_call.py writes GLM's reply as UTF-8, whatever encoding stdout starts with.

On Windows a redirected stdout defaults to cp1252, so non-ASCII characters in the reply crashed
print() and lost the whole answer after the call was paid for. PYTHONIOENCODING=cp1252 reproduces
the same stdout behaviour on every OS. A local stub server stands in for z.ai, so no real model
is called.
"""
from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "glm_call.py"
REPLY = "MODEL: glm-5.2\nVerdict \u2192 clean \u2014 no findings \u2705"
PROXY_VARS = {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"}


@pytest.fixture()
def glm_url():
    """A chat/completions stub that answers every POST with REPLY."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            body = json.dumps({"choices": [{"message": {"content": REPLY}, "finish_reason": "stop"}]}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    httpd = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}/chat/completions"
    httpd.shutdown()
    httpd.server_close()


def test_reply_survives_a_cp1252_stdout(glm_url, tmp_path):
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("review this diff", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k.upper() not in PROXY_VARS and k != "PYTHONUTF8"}
    env.update(
        ZAI_API_KEY="test-key", GLM_URL=glm_url, GLM_RETRIES="0", GLM_TIMEOUT="30",
        PYTHONIOENCODING="cp1252", NO_PROXY="127.0.0.1", no_proxy="127.0.0.1",
    )
    out = tmp_path / "glm.md"
    with open(out, "wb") as fh:  # redirected, as the swarm runs it: `glm-exec.sh ... > glm.md`
        result = subprocess.run(
            [sys.executable, str(SCRIPT), str(prompt)], stdout=fh, stderr=subprocess.PIPE, env=env, timeout=60
        )
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    assert out.read_bytes().decode("utf-8").replace("\r\n", "\n").strip() == REPLY
