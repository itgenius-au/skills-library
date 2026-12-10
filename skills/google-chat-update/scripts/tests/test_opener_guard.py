#!/usr/bin/env python3
"""The new-thread opener rule (SKILL.md Workflow step 5) in code: `post` refuses a long first
message before any token or network call, `reply` is not limited, `--allow-long-post` needs a
reason, and `edit` changes only your own message. Mocked I/O only."""
import importlib.util
import json
import pathlib
import sys

import pytest

MOD_PATH = pathlib.Path(__file__).resolve().parents[1] / "chat-post.py"
_spec = importlib.util.spec_from_file_location("chat_post", MOD_PATH)
chat_post = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chat_post)

THREAD = "spaces/S/threads/T"
MSG = "spaces/S/messages/T.M"
MENTION = "<users/10001>"

LONG_BODY = "\n".join(f"Line {i}: some detail that belongs in a reply." for i in range(12))
ONE_LONG_LINE = "x" * 900
FAKE_TITLE = "*Team Requests question*\nCan someone check the renewal for the customer?"
FOUR_LINES = "a\nb\nc\nd"


def _boom(*a, **k):
    raise AssertionError("the refusal must come before any token or network call")


def _run(monkeypatch, *argv):
    monkeypatch.setattr(chat_post, "CHAT", {})
    monkeypatch.setattr(chat_post, "_write_token", _boom)
    monkeypatch.setattr(chat_post, "_http", _boom)
    monkeypatch.setattr(sys, "argv", ["chat-post.py", *argv])
    chat_post.main()


# --- post refuses what is not an opener -------------------------------------------------------

@pytest.mark.parametrize("text", [LONG_BODY, ONE_LONG_LINE, FAKE_TITLE, FOUR_LINES])
@pytest.mark.parametrize("dry", [[], ["--dry-run"]])
def test_post_refuses_a_long_message_even_under_dry_run(monkeypatch, capsys, tmp_path, text, dry):
    f = tmp_path / "m.txt"
    f.write_text(text, encoding="utf-8")
    with pytest.raises(SystemExit) as e:
        _run(monkeypatch, "post", "spaces/S", "--text-file", str(f), *dry)
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert "short opener" in err and "Workflow step 5" in err
    assert "keep the" in err and "reply" in err and "--allow-long-post" in err


@pytest.mark.parametrize("text", [
    "**Title**\nbody",                                   # markdown double asterisks
    "*Team Requests question* \U0001f64b\nCan someone check?",      # trailing emoji
    "\U0001f4cc *Room is being archived*\nPlease stop posting.",    # leading emoji
    "*Title* " + MENTION + "\nbody",                      # trailing mention
    "*Part 1* - *Part 2*\nbody",                          # two bold spans
    "*Title*:\nbody",                                     # trailing colon
    "\n\n*Title*\nbody",                                  # leading blank lines
    "a\r\nb\r\nc\r\nd",                                   # CRLF line endings count as lines
    "a b c d",                             # unicode line separators count too
])
def test_fake_titles_and_other_line_forms_are_refused(text):
    assert chat_post.opener_problems(text) != []


@pytest.mark.parametrize("text", [
    "*Important* update for the team\nSecond line",         # words outside the span: not a title line
    "**Important** update for the **team**\nSecond line",  # plain words between two double-star spans
    "*Title*\n",                                           # a single bold line
    "Plain title\n*bold second line*",                     # only the FIRST line decides
])
def test_partial_bold_and_single_bold_lines_pass(text):
    assert chat_post.opener_problems(text) == []


@pytest.mark.parametrize("first", ["*a**" * 30 + "x", "*a***" * 40 + "a* x", "*" * 280, "* " * 140])
def test_odd_star_runs_cannot_hang_the_guard(first):
    import time
    start = time.monotonic()
    chat_post.opener_problems(first + "\nbody")
    assert time.monotonic() - start < 1.0


def test_stdin_text_is_checked_too(monkeypatch, capsys):
    import io
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(LONG_BODY.encode())))
    with pytest.raises(SystemExit) as e:
        _run(monkeypatch, "post", "spaces/S", "--text-file", "-")
    assert e.value.code == 2 and "short opener" in capsys.readouterr().err


def test_each_reason_is_named(monkeypatch, capsys):
    for text, needle in [(FOUR_LINES, "4 non-empty lines"), (ONE_LONG_LINE, "900 characters"),
                         (FAKE_TITLE, "fake title")]:
        with pytest.raises(SystemExit):
            _run(monkeypatch, "post", "spaces/S", text)
        assert needle in capsys.readouterr().err


def test_positional_text_is_checked_too(monkeypatch):
    with pytest.raises(SystemExit) as e:
        _run(monkeypatch, "post", "spaces/S", "--identity", "self", ONE_LONG_LINE)
    assert e.value.code == 2


@pytest.mark.parametrize("text", [
    "Skill Name skill \U0001f680",
    "Not urgent for the team",
    "Title line\nsecond line\nthird line",
    "*Bold only opener*",                       # a bold single line is not a fake title
    "a" * 300,                                  # exactly at the limit
])
def test_post_accepts_a_short_opener(monkeypatch, capsys, text):
    monkeypatch.setattr(chat_post, "CHAT", {})
    monkeypatch.setattr(sys, "argv", ["chat-post.py", "post", "spaces/S", text, "--dry-run"])
    chat_post.main()
    head, body = capsys.readouterr().out.split("\n", 1)
    assert head.startswith("DRY-RUN post as bot") and json.loads(body) == {"text": text}


def test_301_characters_is_refused(monkeypatch):
    with pytest.raises(SystemExit):
        _run(monkeypatch, "post", "spaces/S", "a" * 301)


def test_a_mention_is_not_a_shortcut_to_more_characters():
    # a mention is refused, so it never buys room: 300 plain characters is the limit
    assert chat_post.opener_problems("t" * 300) == []
    assert chat_post.opener_problems("t" * 301) != []


# --- no @mention in the opener (SKILL.md Workflow step 5) -------------------------

@pytest.mark.parametrize("text", [
    "Not urgent " + MENTION,
    "Title " + MENTION + "\nsecond line",
    MENTION,
    "Heads up <users/all>",
])
@pytest.mark.parametrize("dry", [[], ["--dry-run"]])
def test_post_refuses_a_mention_in_the_opener_before_any_call(monkeypatch, capsys, text, dry):
    with pytest.raises(SystemExit) as e:
        _run(monkeypatch, "post", "spaces/S", text, *dry)
    err = capsys.readouterr().err
    assert e.value.code == 2 and "mention" in err and "first reply" in err
    assert "--allow-long-post" in err


def test_a_mention_in_a_reply_is_fine(monkeypatch, capsys):
    monkeypatch.setattr(chat_post, "CHAT", {})
    monkeypatch.setattr(sys, "argv", ["chat-post.py", "reply", THREAD, "Not urgent " + MENTION, "--dry-run"])
    chat_post.main()
    assert MENTION in capsys.readouterr().out


def test_a_mention_passes_only_with_the_override_and_its_reason(monkeypatch, capsys):
    monkeypatch.setattr(chat_post, "CHAT", {})
    monkeypatch.setattr(sys, "argv", ["chat-post.py", "post", "spaces/S", "Note " + MENTION, "--dry-run",
                                      "--allow-long-post", "direct message"])
    chat_post.main()
    out = capsys.readouterr().out
    assert "OVERRIDE" in out and MENTION in out


def test_the_fix_text_no_longer_says_mentions_are_allowed():
    assert "mentions allowed" not in chat_post.OPENER_FIX


# --- the override -------------------------------------------------------------------------------

def test_override_with_a_reason_posts_and_echoes_the_reason(monkeypatch, capsys):
    monkeypatch.setattr(chat_post, "CHAT", {})
    monkeypatch.setattr(sys, "argv", ["chat-post.py", "post", "spaces/S", LONG_BODY, "--dry-run",
                                      "--allow-long-post", "direct message, one-message notice"])
    chat_post.main()
    out = capsys.readouterr().out
    assert "OVERRIDE" in out and "direct message, one-message notice" in out
    assert out.count("Line 11") == 1 and "DRY-RUN post as bot" in out


@pytest.mark.parametrize("reason", ["", "   "])
def test_override_needs_a_non_empty_reason(monkeypatch, capsys, reason):
    with pytest.raises(SystemExit) as e:
        _run(monkeypatch, "post", "spaces/S", LONG_BODY, "--allow-long-post", reason)
    assert e.value.code == 2 and "non-empty reason" in capsys.readouterr().err


def test_override_flag_without_a_value_is_a_usage_error(monkeypatch):
    with pytest.raises(SystemExit) as e:
        _run(monkeypatch, "post", "spaces/S", LONG_BODY, "--allow-long-post")
    assert e.value.code == 2


def test_the_default_is_the_rule_not_the_override(monkeypatch):
    args = type("A", (), {})()      # no allow_long_post attribute at all (an older caller)
    with pytest.raises(SystemExit):
        chat_post.check_opener(args, LONG_BODY)


# --- reply is not limited ------------------------------------------------------------------------

def test_reply_accepts_a_long_message(monkeypatch, capsys):
    monkeypatch.setattr(chat_post, "CHAT", {})
    monkeypatch.setattr(sys, "argv", ["chat-post.py", "reply", THREAD, LONG_BODY + "\n" + ONE_LONG_LINE,
                                      "--dry-run"])
    chat_post.main()
    out = capsys.readouterr().out
    assert out.startswith("DRY-RUN reply as bot") and ONE_LONG_LINE in out


def test_reply_with_a_fake_title_is_allowed(monkeypatch, capsys):
    monkeypatch.setattr(chat_post, "CHAT", {})
    monkeypatch.setattr(sys, "argv", ["chat-post.py", "reply", THREAD, FAKE_TITLE, "--dry-run"])
    chat_post.main()
    assert capsys.readouterr().out.startswith("DRY-RUN reply")


# --- edit ------------------------------------------------------------------------------------------

class _Args:
    def __init__(self, text="Short opener", yes=False, dry_run=False, message=MSG):
        self.message, self.text, self.text_file = message, text, None
        self.yes, self.dry_run = yes, dry_run


def _edit_setup(monkeypatch, sender="users/1", readback=None):
    monkeypatch.setattr(chat_post, "CHAT", {"self_user_id": "users/1"})
    monkeypatch.setattr(chat_post, "delete_token", lambda: "TOK")
    state = {"text": "LONG " * 100}
    calls = []

    def fake_http(method, url, token, body=None, tolerate=()):
        calls.append((method, url, body))
        if method == "GET":
            return {"name": MSG, "text": state["text"], "sender": {"name": sender, "displayName": "Pete"}}
        if method == "PATCH":
            state["text"] = body["text"] if readback is None else readback
            return {}
        raise AssertionError(method)

    monkeypatch.setattr(chat_post, "_http", fake_http)
    return calls


def test_edit_refuses_someone_elses_message(monkeypatch, capsys):
    calls = _edit_setup(monkeypatch, sender="users/9")
    with pytest.raises(SystemExit) as e:
        chat_post.cmd_edit(_Args(yes=True))
    assert e.value.code == 2 and "REFUSED" in capsys.readouterr().err
    assert not any(m == "PATCH" for m, _, _ in calls)


def test_edit_previews_without_yes(monkeypatch, capsys):
    calls = _edit_setup(monkeypatch)
    chat_post.cmd_edit(_Args())
    out = capsys.readouterr().out
    assert "WOULD EDIT" in out and "Old text: LONG" in out and "New text: Short opener" in out
    assert "may not send a ping" in out
    assert [m for m, _, _ in calls] == ["GET"]


def test_edit_with_yes_patches_text_only_and_reads_back(monkeypatch, capsys):
    calls = _edit_setup(monkeypatch)
    chat_post.cmd_edit(_Args(yes=True))
    assert f"EDITED {MSG}" in capsys.readouterr().out
    assert [m for m, _, _ in calls] == ["GET", "PATCH", "GET"]
    patch = calls[1]
    assert patch[1].endswith("/" + MSG + "?updateMask=text") and patch[2] == {"text": "Short opener"}


def test_edit_fails_loudly_when_the_readback_differs(monkeypatch, capsys):
    _edit_setup(monkeypatch, readback="something else")
    with pytest.raises(SystemExit) as e:
        chat_post.cmd_edit(_Args(yes=True))
    assert e.value.code == 1 and "EDIT NOT VERIFIED" in capsys.readouterr().err


def test_edit_needs_self_user_id(monkeypatch):
    monkeypatch.setattr(chat_post, "CHAT", {})
    monkeypatch.setattr(chat_post, "_http", _boom)
    with pytest.raises(SystemExit) as e:
        chat_post.cmd_edit(_Args(yes=True))
    assert "self_user_id" in str(e.value)


def test_edit_rejects_the_slash_form_and_dry_run_makes_no_call(monkeypatch, capsys):
    monkeypatch.setattr(chat_post, "CHAT", {})
    monkeypatch.setattr(chat_post, "_http", _boom)
    monkeypatch.setattr(chat_post, "delete_token", _boom)
    with pytest.raises(SystemExit) as e:
        chat_post.cmd_edit(_Args(message="spaces/S/messages/T/M"))
    assert "Invalid message resource name" in str(e.value)
    chat_post.cmd_edit(_Args(dry_run=True, yes=True))
    out = capsys.readouterr().out
    assert "DRY-RUN edit" in out and "updateMask=text" in out
