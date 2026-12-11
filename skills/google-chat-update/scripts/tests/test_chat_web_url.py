#!/usr/bin/env python3
"""post, reply and read-thread print a `URL:` line a person can open, so a report can link the space and
thread (house rule "Links: every mention"). No network: urlopen and the tokens are stubbed."""
import importlib.util
import io
import json
import pathlib
import sys
import types
import urllib.parse

import pytest

MOD_PATH = pathlib.Path(__file__).resolve().parents[1] / "chat-post.py"
_spec = importlib.util.spec_from_file_location("chat_post", MOD_PATH)
chat_post = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chat_post)

SPACE = "spaces/AAQA-Example1"
THREAD = f"{SPACE}/threads/threadEx001"
THREAD_URL = "https://chat.google.com/room/AAQA-Example1/threadEx001"


@pytest.mark.parametrize("name, url", [
    (THREAD, THREAD_URL),
    (SPACE, "https://chat.google.com/room/AAQA-Example1"),
    (f"{SPACE}/messages/threadEx001.m2", "https://chat.google.com/room/AAQA-Example1"),
    (None, None),
    ("", None),
    ("users/123", None),
    ("spaces/A/threads/T/extra", None),
    ("spaces/A B/threads/T", None),
])
def test_chat_web_url_maps_api_names_and_refuses_anything_else(name, url):
    assert chat_post.chat_web_url(name) == url


def _sent(monkeypatch, capsys, *argv, thread: str | None = THREAD):
    """Run main() for a live bot post or reply; the API answers with a message in `thread`."""
    resp = {"name": f"{SPACE}/messages/threadEx001.NEW", "thread": {"name": thread} if thread else None,
            "sender": {"name": "users/bot", "displayName": "Bot", "type": "BOT"}}
    calls = []

    def fake_http(method, url, token, body=None, tolerate=()):
        calls.append((method, url))
        return resp

    monkeypatch.setattr(chat_post, "CHAT", {"bot_user_id": "users/bot", "bot_display_name": "Bot"})
    monkeypatch.setattr(chat_post, "_http", fake_http)
    monkeypatch.setattr(chat_post, "_write_token", lambda identity: "TOK")
    monkeypatch.setattr(sys, "argv", ["chat-post.py", *argv])
    chat_post.main()
    return capsys.readouterr().out, calls


def test_reply_prints_the_thread_url_after_posted_and_thread(monkeypatch, capsys):
    out, calls = _sent(monkeypatch, capsys, "reply", THREAD, "hello", "--identity", "bot")
    assert calls and calls[0][0] == "POST"
    lines = out.splitlines()
    i = lines.index(f"Posted: {SPACE}/messages/threadEx001.NEW")
    assert lines[i + 1:i + 3] == [f"Thread: {THREAD}", f"URL: {THREAD_URL}"]


def test_post_prints_the_new_thread_url(monkeypatch, capsys):
    out, _ = _sent(monkeypatch, capsys, "post", SPACE, "hello", "--identity", "bot")
    assert f"URL: {THREAD_URL}" in out.splitlines()


def test_a_reply_with_no_thread_in_the_response_links_the_space(monkeypatch, capsys):
    out, _ = _sent(monkeypatch, capsys, "reply", THREAD, "hello", "--identity", "bot", thread=None)
    assert "URL: https://chat.google.com/room/AAQA-Example1" in out.splitlines()


@pytest.fixture
def read_api(monkeypatch):
    def urlopen(req, timeout=None):
        assert urllib.parse.urlparse(req.full_url).path.endswith("/messages")
        return io.BytesIO(json.dumps({"messages": [
            {"name": f"{SPACE}/messages/threadEx001.m1", "createTime": "2026-11-01T00:00:00Z",
             "sender": {"name": "users/1", "type": "HUMAN"}, "text": "first"}]}).encode())

    monkeypatch.setattr(chat_post, "CHAT", {})
    monkeypatch.setattr(chat_post, "read_token", lambda: "TOK")
    monkeypatch.setattr(chat_post.urllib.request, "urlopen", urlopen)


def test_read_thread_prints_the_url_after_the_total(read_api, capsys):
    chat_post.cmd_read_thread(types.SimpleNamespace(thread=THREAD, full=False, json=False))
    lines = capsys.readouterr().out.splitlines()
    assert lines[-2:] == [f"TOTAL 1 message(s) in {THREAD}", f"URL: {THREAD_URL}"]


def test_read_thread_json_keeps_stdout_pure_json(read_api, capsys):
    chat_post.cmd_read_thread(types.SimpleNamespace(thread=THREAD, full=False, json=True))
    out = capsys.readouterr().out
    assert "URL:" not in out
    assert [json.loads(line)["text"] for line in out.splitlines()] == ["first"]
