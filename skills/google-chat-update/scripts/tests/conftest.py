"""Shared test guards: no test may run a real subprocess (gcloud) or reach the network.

A test that needs either fakes it with monkeypatch. Anything it did not fake fails here,
loudly, instead of reading a real secret or minting a real access token.

Also points GOOGLE_CHAT_UPDATE_CONFIG at a nonexistent path before test modules import
chat-post.py, so a developer's real ~/.claude/google-chat-update.config.json never leaks in.
"""
import os
import socket
import subprocess
import tempfile
import urllib.request

import pytest

os.environ["GOOGLE_CHAT_UPDATE_CONFIG"] = os.path.join(
    tempfile.mkdtemp(prefix="chat-update-no-config-"), "missing.json"
)


@pytest.fixture(autouse=True)
def no_real_subprocess_or_network(monkeypatch, tmp_path):
    def blocked(*a, **k):
        raise AssertionError("real subprocess or network call in a test: fake it instead")

    for name in ("run", "check_output", "check_call", "call", "Popen"):
        monkeypatch.setattr(subprocess, name, blocked)
    monkeypatch.setattr(urllib.request, "urlopen", blocked)
    monkeypatch.setattr(socket.socket, "connect", blocked)
    monkeypatch.setattr(socket, "create_connection", blocked)
    monkeypatch.setenv("GOOGLE_CHAT_UPDATE_CONFIG", str(tmp_path / "missing.json"))
