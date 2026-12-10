#!/usr/bin/env python3
"""Unit tests for `unreact-opener` and `react-opener --clear` in chat-post.py.

Both remove YOUR OWN reaction from a thread's opening message and never touch anyone
else's. Mocked HTTP only: no network, no gcloud, no Secret Manager. Same import style as
test_react_opener.py.
"""
import importlib.util
import pathlib
import sys

import pytest

MOD_PATH = pathlib.Path(__file__).resolve().parents[1] / "chat-post.py"
_spec = importlib.util.spec_from_file_location("chat_post", MOD_PATH)
chat_post = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chat_post)

EYE = "\U0001F441"
OPENER = "spaces/S/messages/T.ROOT"
THREAD = "spaces/S/threads/T"
BASE = "https://chat.googleapis.com/v1/"


class _Args:
    def __init__(self, thread=THREAD, emoji=None, dry_run=False, clear=None):
        self.thread = thread
        self.emoji = emoji
        self.dry_run = dry_run
        self.clear = clear


def _stub_common(monkeypatch, chat):
    monkeypatch.setattr(chat_post, "CHAT", chat)
    monkeypatch.setattr(chat_post, "resolve_react_plan", lambda *a, **k: {"source": "admin_dwd"})
    monkeypatch.setattr(chat_post, "react_token", lambda plan: "TOK")
    monkeypatch.setattr(chat_post, "find_thread_opener",
                        lambda thread, token: {"name": OPENER, "createTime": "t"})


def _rx(rname, user, emoji):
    return {"name": OPENER + "/reactions/" + rname, "user": {"name": user}, "emoji": {"unicode": emoji}}


class _FakeChat:
    """Mock reactions state for the opener. GET lists, DELETE removes by name, POST adds."""

    def __init__(self, reactions, ignore_delete=False, post_user="users/1"):
        self.reactions = list(reactions)
        self.ignore_delete = ignore_delete
        self.post_user = post_user
        self.calls = []

    def __call__(self, method, url, token, body=None, tolerate=()):
        self.calls.append((method, url))
        if method == "GET":
            return {"reactions": list(self.reactions)}
        if method == "DELETE":
            rname = url.split("/v1/", 1)[1]
            if not self.ignore_delete:
                self.reactions = [r for r in self.reactions if r["name"] != rname]
            return {}
        if method == "POST":
            return {"name": OPENER + "/reactions/NEW", "user": {"name": self.post_user},
                    "emoji": body["emoji"]}
        raise AssertionError(f"unexpected {method} {url}")

    def methods(self):
        return [m for m, _ in self.calls]

    def deletes(self):
        return [u for m, u in self.calls if m == "DELETE"]


def _no_http(*a, **k):
    raise AssertionError("no HTTP expected")


# --- unreact-opener ---

def test_unreact_deletes_only_own_matching_reaction(monkeypatch, capsys):
    _stub_common(monkeypatch, {"self_user_id": "users/1"})
    fake = _FakeChat([
        _rx("MINE", "users/1", EYE + "️"),   # own eye, variation-selector form
        _rx("OTHER", "users/9", EYE),             # a teammate's eye
        _rx("TICK", "users/1", "✅"),             # own tick
    ])
    monkeypatch.setattr(chat_post, "_http", fake)
    chat_post.cmd_unreact_opener(_Args())
    assert fake.deletes() == [BASE + OPENER + "/reactions/MINE"]
    assert {r["name"] for r in fake.reactions} == {OPENER + "/reactions/OTHER", OPENER + "/reactions/TICK"}
    assert "Removed" in capsys.readouterr().out


def test_unreact_nothing_to_remove_exits_zero(monkeypatch, capsys):
    _stub_common(monkeypatch, {"self_user_id": "users/1"})
    fake = _FakeChat([_rx("OTHER", "users/9", EYE)])
    monkeypatch.setattr(chat_post, "_http", fake)
    chat_post.cmd_unreact_opener(_Args())   # returns without SystemExit
    assert fake.deletes() == []
    assert "Nothing to remove" in capsys.readouterr().out


def test_unreact_exits_nonzero_when_still_present(monkeypatch):
    _stub_common(monkeypatch, {"self_user_id": "users/1"})
    fake = _FakeChat([_rx("MINE", "users/1", EYE)], ignore_delete=True)
    monkeypatch.setattr(chat_post, "_http", fake)
    with pytest.raises(SystemExit) as e:
        chat_post.cmd_unreact_opener(_Args())
    assert e.value.code not in (0, None)


def test_unreact_needs_self_user_id(monkeypatch):
    _stub_common(monkeypatch, {})
    monkeypatch.setattr(chat_post, "_http", _no_http)
    with pytest.raises(SystemExit):
        chat_post.cmd_unreact_opener(_Args())


def test_unreact_dry_run_makes_no_http(monkeypatch, capsys):
    _stub_common(monkeypatch, {"self_user_id": "users/1"})
    monkeypatch.setattr(chat_post, "_http", _no_http)
    chat_post.cmd_unreact_opener(_Args(dry_run=True))
    assert "DRY-RUN unreact-opener" in capsys.readouterr().out


def test_unreact_rejects_bad_thread(monkeypatch):
    with pytest.raises(SystemExit):
        chat_post.cmd_unreact_opener(_Args(thread="spaces/S/messages/M"))


def test_unreact_defaults_to_configured_pickup_emoji(monkeypatch):
    _stub_common(monkeypatch, {"self_user_id": "users/1", "react_emoji": "\U0001F440"})
    fake = _FakeChat([_rx("EYES", "users/1", "\U0001F440"), _rx("EYE", "users/1", EYE)])
    monkeypatch.setattr(chat_post, "_http", fake)
    chat_post.cmd_unreact_opener(_Args())
    assert fake.deletes() == [BASE + OPENER + "/reactions/EYES"]


# --- react-opener --clear ---

def test_clear_adds_tick_then_removes_own_eye(monkeypatch):
    _stub_common(monkeypatch, {"self_user_id": "users/1"})
    fake = _FakeChat([_rx("MINE", "users/1", EYE), _rx("OTHER", "users/9", EYE)])
    monkeypatch.setattr(chat_post, "_http", fake)
    chat_post.cmd_react_opener(_Args(emoji="✅", clear=True))
    assert fake.methods().index("POST") < fake.methods().index("DELETE")   # tick first
    assert fake.deletes() == [BASE + OPENER + "/reactions/MINE"]
    assert OPENER + "/reactions/OTHER" in {r["name"] for r in fake.reactions}


def test_clear_with_explicit_emoji(monkeypatch):
    _stub_common(monkeypatch, {"self_user_id": "users/1"})
    fake = _FakeChat([_rx("EYES", "users/1", "\U0001F440"), _rx("EYE", "users/1", EYE)])
    monkeypatch.setattr(chat_post, "_http", fake)
    chat_post.cmd_react_opener(_Args(emoji="✅", clear="\U0001F440"))
    assert fake.deletes() == [BASE + OPENER + "/reactions/EYES"]


def test_clear_keeps_eye_when_tick_fails(monkeypatch):
    _stub_common(monkeypatch, {"self_user_id": "users/1"})
    calls = []

    def http(method, url, token, body=None, tolerate=()):
        calls.append(method)
        if method == "GET":
            return {"reactions": []}
        if method == "POST":
            raise SystemExit(1)
        raise AssertionError("must not DELETE when the tick failed")

    monkeypatch.setattr(chat_post, "_http", http)
    with pytest.raises(SystemExit):
        chat_post.cmd_react_opener(_Args(emoji="✅", clear=True))
    assert "DELETE" not in calls


def test_clear_keeps_eye_when_tick_has_wrong_identity(monkeypatch):
    _stub_common(monkeypatch, {"self_user_id": "users/1"})
    fake = _FakeChat([_rx("MINE", "users/1", EYE)], post_user="users/WRONG")
    monkeypatch.setattr(chat_post, "_http", fake)
    with pytest.raises(SystemExit) as e:
        chat_post.cmd_react_opener(_Args(emoji="✅", clear=True))
    assert e.value.code == 3
    assert fake.deletes() == []


def test_clear_still_clears_when_tick_already_there(monkeypatch):
    _stub_common(monkeypatch, {"self_user_id": "users/1"})
    fake = _FakeChat([_rx("TICK", "users/1", "✅"), _rx("MINE", "users/1", EYE)])
    monkeypatch.setattr(chat_post, "_http", fake)
    chat_post.cmd_react_opener(_Args(emoji="✅", clear=True))   # a re-run is safe
    assert "POST" not in fake.methods()
    assert fake.deletes() == [BASE + OPENER + "/reactions/MINE"]


def test_clear_dry_run_makes_no_http(monkeypatch, capsys):
    _stub_common(monkeypatch, {"self_user_id": "users/1"})
    monkeypatch.setattr(chat_post, "_http", _no_http)
    chat_post.cmd_react_opener(_Args(emoji="✅", clear=True, dry_run=True))
    assert "removes only YOUR OWN" in capsys.readouterr().out


def test_clear_needs_self_user_id(monkeypatch):
    _stub_common(monkeypatch, {})
    monkeypatch.setattr(chat_post, "_http", _no_http)
    with pytest.raises(SystemExit):
        chat_post.cmd_react_opener(_Args(emoji="✅", clear=True))


def test_react_opener_without_clear_never_deletes(monkeypatch):
    _stub_common(monkeypatch, {"self_user_id": "users/1"})
    fake = _FakeChat([_rx("MINE", "users/1", EYE)])
    monkeypatch.setattr(chat_post, "_http", fake)
    chat_post.cmd_react_opener(_Args(emoji="✅"))
    assert "DELETE" not in fake.methods()


# --- _http and CLI wiring ---

def test_http_returns_empty_dict_for_empty_body(monkeypatch):
    class Resp:
        def read(self):
            return b""
    monkeypatch.setattr(chat_post.urllib.request, "urlopen", lambda req, timeout=None: Resp())
    assert chat_post._http("DELETE", "https://x/y", "TOK") == {}


def test_cli_wiring_for_clear_and_unreact(monkeypatch):
    seen = {}
    monkeypatch.setattr(chat_post, "cmd_react_opener", lambda a: seen.setdefault("react", a))
    monkeypatch.setattr(chat_post, "cmd_unreact_opener", lambda a: seen.setdefault("unreact", a))
    monkeypatch.setattr(sys, "argv", ["chat-post.py", "react-opener", THREAD, "✅", "--clear"])
    chat_post.main()
    assert seen["react"].clear is True and seen["react"].emoji == "✅"
    seen.clear()
    monkeypatch.setattr(sys, "argv", ["chat-post.py", "react-opener", THREAD, "✅", "--clear", EYE])
    chat_post.main()
    assert seen["react"].clear == EYE
    monkeypatch.setattr(sys, "argv", ["chat-post.py", "unreact-opener", THREAD])
    chat_post.main()
    assert seen["unreact"].thread == THREAD
