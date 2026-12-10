#!/usr/bin/env python3
"""Read commands with --identity user (stored user OAuth, no DWD) and the default read identity.
No network: every token mint and HTTP call is stubbed."""
import argparse
import importlib.util
import pathlib

import pytest

MOD_PATH = pathlib.Path(__file__).resolve().parents[1] / "chat-post.py"
_spec = importlib.util.spec_from_file_location("chat_post", MOD_PATH)
chat_post = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chat_post)


@pytest.fixture(autouse=True)
def _stub_tokens(monkeypatch):
    def no_admin(*a, **k):
        raise AssertionError("admin SA key read in a user-identity read")
    monkeypatch.setattr(chat_post, "_load_sa_key", no_admin)
    monkeypatch.setattr(chat_post, "user_write_token", lambda: "USER-TOK")
    monkeypatch.setattr(chat_post, "CHAT", {})


def test_explicit_user_identity_uses_user_token():
    assert chat_post.read_token("user") == "USER-TOK"


def test_default_is_user_when_no_admin_sa_and_user_oauth_set(monkeypatch):
    monkeypatch.setattr(chat_post, "CHAT", {"user_oauth_secret": "agent-oauth"})
    assert chat_post.default_read_identity() == "user"
    assert chat_post.read_token() == "USER-TOK"


def test_default_is_admin_when_admin_sa_set(monkeypatch):
    monkeypatch.setattr(chat_post, "CHAT", {"admin_sa_secret": "admin-sa", "user_oauth_secret": "x"})
    assert chat_post.default_read_identity() == "admin"


def test_default_is_admin_when_nothing_set_positive_control():
    # Positive control: with no user OAuth, the old admin path is still chosen (and fails loud
    # on the missing admin config), never a silent user read.
    assert chat_post.default_read_identity() == "admin"
    with pytest.raises((SystemExit, AssertionError)):
        chat_post.read_token()


def test_config_default_read_identity_wins(monkeypatch):
    monkeypatch.setattr(chat_post, "CHAT", {"admin_sa_secret": "admin-sa", "default_read_identity": "user"})
    assert chat_post.default_read_identity() == "user"


def test_read_token_for_passes_the_flag(monkeypatch):
    seen = []
    monkeypatch.setattr(chat_post, "read_token", lambda *a: seen.append(a) or "T")
    chat_post._read_token_for(argparse.Namespace(identity="user"))
    chat_post._read_token_for(argparse.Namespace(identity=None))
    chat_post._read_token_for(argparse.Namespace())
    assert seen == [("user",), (), ()]


@pytest.mark.parametrize("cmd,func", [
    (["list", "spaces/S"], "cmd_list"),
    (["search", "spaces/S", "term"], "cmd_search"),
    (["find"], "cmd_find"),
    (["read-thread", "spaces/S/threads/T"], "cmd_read_thread"),
    (["who-reacted", "spaces/S/messages/T.M"], "cmd_who_reacted"),
])
def test_read_commands_accept_identity_user(monkeypatch, cmd, func):
    seen = []
    monkeypatch.setattr(chat_post, func, lambda args: seen.append(args.identity))
    monkeypatch.setattr(chat_post.sys, "argv", ["chat-post.py"] + cmd + ["--identity", "user"])
    chat_post.main()
    assert seen == ["user"]


def test_list_with_identity_user_never_reads_admin_key(monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(chat_post, "_http", lambda m, u, t, *a, **k: calls.append(t) or {"messages": []})
    chat_post.cmd_list(argparse.Namespace(space="spaces/S", limit=5, full=False, identity="user"))
    assert calls == ["USER-TOK"]


def test_find_fails_when_every_space_read_fails(monkeypatch, capsys):
    import datetime
    now = datetime.datetime.now(datetime.timezone.utc)
    active = now.strftime("%Y-%m-%dT%H:%M:%S.000000Z")

    def fake_http(method, url, token, *a, **k):
        if "/messages" in url:
            return {"__tolerated__": 403}
        return {"spaces": [{"name": "spaces/A", "lastActiveTime": active}]}
    monkeypatch.setattr(chat_post, "_http", fake_http)
    with pytest.raises(SystemExit) as e:
        chat_post.cmd_find(argparse.Namespace(days=3, per=3, top=20, identity="user"))
    assert "chat.messages.readonly" in str(e.value.code)


def test_explicit_admin_beats_the_user_default(monkeypatch):
    monkeypatch.setattr(chat_post, "CHAT", {"user_oauth_secret": "agent-oauth"})
    with pytest.raises(SystemExit):        # the admin path, failing loud on its missing config
        chat_post.read_token("admin")


def test_config_admin_beats_the_heuristic(monkeypatch):
    monkeypatch.setattr(chat_post, "CHAT", {"user_oauth_secret": "x", "default_read_identity": "admin"})
    assert chat_post.default_read_identity() == "admin"


def test_bad_config_read_identity_is_refused(monkeypatch):
    monkeypatch.setattr(chat_post, "CHAT", {"default_read_identity": "bot"})
    with pytest.raises(SystemExit):
        chat_post.default_read_identity()


def test_personal_oauth_alone_does_not_switch_reads(monkeypatch):
    monkeypatch.setattr(chat_post, "CHAT", {"personal_oauth_secret": "react-only"})
    assert chat_post.default_read_identity() == "admin"
