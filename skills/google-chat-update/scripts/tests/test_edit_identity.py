#!/usr/bin/env python3
"""`edit --identity bot|self|user`: the bot edits with its app token and the user with the user-OAuth
token, each on its own message only; the sender
guard checks the bot's configured id, the default stays self, and the read-back lists mentions and
warns when lastUpdateTime did not move. Mocked I/O only."""
import importlib.util
import pathlib
import re
import sys

import pytest

MOD_PATH = pathlib.Path(__file__).resolve().parents[1] / "chat-post.py"
_spec = importlib.util.spec_from_file_location("chat_post_edit_identity", MOD_PATH)
chat_post = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chat_post)

MSG = "spaces/S/messages/T.M"
BOT = "users/200"
SELF = "users/1"


def _boom(*a, **k):
    raise AssertionError("no token or network call expected here")


class _Args:
    def __init__(self, text="Short opener", yes=True, dry_run=False, identity=None, message=MSG):
        self.message, self.text, self.text_file = message, text, None
        self.yes, self.dry_run, self.identity = yes, dry_run, identity


def _setup(monkeypatch, chat, sender, display="Bot", old="LONG " * 50, readback=None,
           before_ts=None, after_ts="2026-11-11T22:00:00Z", annotations=None):
    monkeypatch.setattr(chat_post, "CHAT", chat)
    tokens = {"bot": [], "self": []}
    monkeypatch.setattr(chat_post, "bot_write_token", lambda: tokens["bot"].append(1) or "BOT")
    monkeypatch.setattr(chat_post, "delete_token", lambda: tokens["self"].append(1) or "SELF")
    monkeypatch.setattr(chat_post, "user_write_token", _boom)  # self and bot never use the user token
    state = {"text": old, "formatted": old, "ts": before_ts, "patched": False}
    calls = []

    def fake_http(method, url, token, body=None, tolerate=()):
        calls.append((method, token, body, url))
        if method == "GET":
            # Like the API: `text` shows a mention rendered as @Name, `formattedText` keeps <users/ID>.
            m = {"name": MSG, "text": state["text"], "formattedText": state["formatted"],
                 "sender": {"name": sender, "displayName": display}}
            if state["ts"]:
                m["lastUpdateTime"] = state["ts"]
            if state["patched"] and annotations is not None:
                m["annotations"] = annotations
            return m
        if method == "PATCH":
            sent = body["text"] if readback is None else readback
            state["formatted"] = sent
            state["text"] = re.sub(r"<users/(\d+)>", r"@User\1", sent)
            state["ts"] = after_ts
            state["patched"] = True
            return {}
        raise AssertionError(method)

    monkeypatch.setattr(chat_post, "_http", fake_http)
    return calls, tokens


def test_bot_edits_its_own_message_with_the_bot_token(monkeypatch, capsys):
    calls, tokens = _setup(monkeypatch, {"bot_user_id": BOT}, sender=BOT)
    chat_post.cmd_edit(_Args(identity="bot"))
    assert f"EDITED {MSG}" in capsys.readouterr().out
    assert [c[0] for c in calls] == ["GET", "PATCH", "GET"]
    assert {c[1] for c in calls} == {"BOT"} and tokens == {"bot": [1], "self": []}
    patch = calls[1]
    assert patch[3].endswith("/" + MSG + "?updateMask=text") and patch[2] == {"text": "Short opener"}


def test_bot_previews_without_yes_and_makes_no_patch(monkeypatch, capsys):
    calls, _ = _setup(monkeypatch, {"bot_user_id": BOT}, sender=BOT)
    chat_post.cmd_edit(_Args(identity="bot", yes=False))
    assert "WOULD EDIT" in capsys.readouterr().out
    assert [c[0] for c in calls] == ["GET"]


def test_a_new_mention_reads_back_rendered_and_still_verifies(monkeypatch, capsys):
    _setup(monkeypatch, {"bot_user_id": BOT}, sender=BOT)
    chat_post.cmd_edit(_Args(identity="bot", text="Hi <users/77>"))
    assert f"EDITED {MSG}" in capsys.readouterr().out


def test_a_wrong_mention_on_read_back_fails(monkeypatch, capsys):
    _setup(monkeypatch, {"bot_user_id": BOT}, sender=BOT, readback="Hi <users/78>")
    with pytest.raises(SystemExit) as e:
        chat_post.cmd_edit(_Args(identity="bot", text="Hi <users/77>"))
    assert e.value.code == 1 and "EDIT NOT VERIFIED" in capsys.readouterr().err


def test_bot_refuses_a_message_it_did_not_send(monkeypatch, capsys):
    calls, _ = _setup(monkeypatch, {"bot_user_id": BOT, "self_user_id": SELF}, sender=SELF)
    with pytest.raises(SystemExit) as e:
        chat_post.cmd_edit(_Args(identity="bot"))
    assert e.value.code == 2 and "REFUSED" in capsys.readouterr().err
    assert "PATCH" not in [c[0] for c in calls]


def test_bot_display_name_is_the_fallback_check(monkeypatch, capsys):
    calls, _ = _setup(monkeypatch, {"bot_display_name": "Acme Bot"}, sender=BOT, display="Acme Bot")
    chat_post.cmd_edit(_Args(identity="bot"))
    assert f"EDITED {MSG}" in capsys.readouterr().out


def test_bot_display_name_mismatch_is_refused(monkeypatch, capsys):
    calls, _ = _setup(monkeypatch, {"bot_display_name": "Acme Bot"}, sender=BOT, display="Other Bot")
    with pytest.raises(SystemExit) as e:
        chat_post.cmd_edit(_Args(identity="bot"))
    assert e.value.code == 2 and "PATCH" not in [c[0] for c in calls]


def test_bot_with_no_id_or_name_refuses_before_any_call(monkeypatch):
    monkeypatch.setattr(chat_post, "CHAT", {"self_user_id": SELF})
    monkeypatch.setattr(chat_post, "bot_write_token", _boom)
    monkeypatch.setattr(chat_post, "delete_token", _boom)
    monkeypatch.setattr(chat_post, "_http", _boom)
    with pytest.raises(SystemExit) as e:
        chat_post.cmd_edit(_Args(identity="bot"))
    assert "bot_user_id" in str(e.value)


def test_default_identity_is_still_self(monkeypatch, capsys):
    calls, tokens = _setup(monkeypatch, {"self_user_id": SELF, "default_write_identity": "bot"}, sender=SELF)
    chat_post.cmd_edit(_Args(identity=None))
    assert f"EDITED {MSG}" in capsys.readouterr().out
    assert tokens == {"bot": [], "self": [1]}


def test_mentions_are_listed_after_the_edit(monkeypatch, capsys):
    ann = [{"type": "USER_MENTION", "userMention": {"user": {"name": "users/77"}}},
           {"type": "SLASH_COMMAND"}]
    _setup(monkeypatch, {"bot_user_id": BOT}, sender=BOT, annotations=ann)
    chat_post.cmd_edit(_Args(identity="bot", text="Hi <users/77>"))
    out = capsys.readouterr().out
    assert "Mentions: users/77" in out and "may not send a ping" in out


def test_no_mentions_says_none(monkeypatch, capsys):
    _setup(monkeypatch, {"bot_user_id": BOT}, sender=BOT, annotations=[])
    chat_post.cmd_edit(_Args(identity="bot"))
    assert "Mentions: none" in capsys.readouterr().out


def test_an_unmoved_last_update_time_is_a_warning_not_a_failure(monkeypatch, capsys):
    _setup(monkeypatch, {"self_user_id": SELF}, sender=SELF,
           before_ts="2026-11-01T00:00:00Z", after_ts="2026-11-01T00:00:00Z")
    chat_post.cmd_edit(_Args())
    cap = capsys.readouterr()
    assert f"EDITED {MSG}" in cap.out and "lastUpdateTime" in cap.err and "WARNING" in cap.err


def test_a_moved_last_update_time_gives_no_warning(monkeypatch, capsys):
    _setup(monkeypatch, {"self_user_id": SELF}, sender=SELF, before_ts="2026-11-01T00:00:00Z")
    chat_post.cmd_edit(_Args())
    assert "WARNING" not in capsys.readouterr().err


def test_bot_readback_mismatch_still_fails_loudly(monkeypatch, capsys):
    _setup(monkeypatch, {"bot_user_id": BOT}, sender=BOT, readback="something else")
    with pytest.raises(SystemExit) as e:
        chat_post.cmd_edit(_Args(identity="bot"))
    assert e.value.code == 1 and "EDIT NOT VERIFIED" in capsys.readouterr().err


def test_cli_dry_run_as_bot_makes_no_call(monkeypatch, capsys):
    monkeypatch.setattr(chat_post, "CHAT", {})
    monkeypatch.setattr(chat_post, "bot_write_token", _boom)
    monkeypatch.setattr(chat_post, "delete_token", _boom)
    monkeypatch.setattr(chat_post, "_http", _boom)
    monkeypatch.setattr(sys, "argv", ["chat-post.py", "edit", MSG, "New", "--identity", "bot", "--dry-run"])
    chat_post.main()
    out = capsys.readouterr().out
    assert "DRY-RUN edit as bot" in out and "bot_user_id" in out


def _user_token(monkeypatch):
    used = []
    monkeypatch.setattr(chat_post, "user_write_token", lambda: used.append(1) or "USER")
    return used


def test_user_edits_its_own_message_with_the_user_token(monkeypatch, capsys):
    calls, tokens = _setup(monkeypatch, {"self_user_id": SELF}, sender=SELF)
    used = _user_token(monkeypatch)
    chat_post.cmd_edit(_Args(identity="user"))
    assert f"EDITED {MSG}" in capsys.readouterr().out
    assert [c[0] for c in calls] == ["GET", "PATCH", "GET"]
    assert {c[1] for c in calls} == {"USER"} and used == [1] and tokens == {"bot": [], "self": []}
    assert calls[1][3].endswith("/" + MSG + "?updateMask=text") and calls[1][2] == {"text": "Short opener"}


def test_user_previews_without_yes_and_makes_no_patch(monkeypatch, capsys):
    calls, tokens = _setup(monkeypatch, {"self_user_id": SELF}, sender=SELF)
    used = _user_token(monkeypatch)
    chat_post.cmd_edit(_Args(identity="user", yes=False))
    assert "WOULD EDIT" in capsys.readouterr().out
    assert [(c[0], c[1]) for c in calls] == [("GET", "USER")]
    assert used == [1] and tokens == {"bot": [], "self": []}


def test_user_refuses_a_message_it_did_not_send(monkeypatch, capsys):
    calls, tokens = _setup(monkeypatch, {"self_user_id": SELF}, sender="users/999")
    used = _user_token(monkeypatch)
    with pytest.raises(SystemExit) as e:
        chat_post.cmd_edit(_Args(identity="user"))
    assert e.value.code == 2 and "REFUSED" in capsys.readouterr().err
    assert [(c[0], c[1]) for c in calls] == [("GET", "USER")]
    assert used == [1] and tokens == {"bot": [], "self": []}


def test_user_with_no_self_user_id_refuses_before_any_call(monkeypatch):
    monkeypatch.setattr(chat_post, "CHAT", {"bot_user_id": BOT})
    monkeypatch.setattr(chat_post, "user_write_token", _boom)
    monkeypatch.setattr(chat_post, "delete_token", _boom)
    monkeypatch.setattr(chat_post, "_http", _boom)
    with pytest.raises(SystemExit) as e:
        chat_post.cmd_edit(_Args(identity="user"))
    assert "self_user_id" in str(e.value)


def test_cli_dry_run_as_user_makes_no_call(monkeypatch, capsys):
    monkeypatch.setattr(chat_post, "CHAT", {})
    monkeypatch.setattr(chat_post, "user_write_token", _boom)
    monkeypatch.setattr(chat_post, "delete_token", _boom)
    monkeypatch.setattr(chat_post, "_http", _boom)
    monkeypatch.setattr(sys, "argv", ["chat-post.py", "edit", MSG, "New", "--identity", "user", "--dry-run"])
    chat_post.main()
    out = capsys.readouterr().out
    assert "DRY-RUN edit as user (user OAuth" in out and "chat.self_user_id" in out
