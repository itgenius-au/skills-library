#!/usr/bin/env python3
"""Unit tests for `move-into-thread` (re-post each message as its author, then delete the
originals). A fake in-memory Chat space; no network, no gcloud, no Secret Manager."""
import importlib.util
import pathlib
import urllib.parse

import pytest

MOD_PATH = pathlib.Path(__file__).resolve().parents[1] / "chat-post.py"
_spec = importlib.util.spec_from_file_location("chat_post", MOD_PATH)
chat_post = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chat_post)

SP = "spaces/S"
TARGET = f"{SP}/threads/TGT"
SRC = f"{SP}/threads/SRC"
USERS = {"users/1": "op@example.com", "users/2": "ann@example.com", "users/3": "bob@example.com"}
EMAIL_TO_UID = {v: k for k, v in USERS.items()}


def msg(name, uid, text, t, kind="HUMAN", **extra):
    thread = f"{SP}/threads/{name.split('/messages/', 1)[1].split('.', 1)[0]}"
    m = {"name": name, "sender": {"name": uid, "type": kind}, "text": text,
         "createTime": t, "thread": {"name": thread}}
    m.update(extra)
    return m


class Space:
    """The fake Chat space the patched _http talks to."""

    def __init__(self, msgs):
        self.msgs = {m["name"]: m for m in msgs}
        self.calls = []
        self.n = 0
        self.after_post = None  # hook to change the source mid-run

    def thread(self, thread):
        return sorted((m for m in self.msgs.values() if m["thread"]["name"] == thread),
                      key=lambda m: m["createTime"])

    def http(self, method, url, token, body=None, tolerate=()):
        self.calls.append((method, url, token, body))
        if "admin.googleapis.com" in url:
            uid = "users/" + urllib.parse.urlparse(url).path.rsplit("/", 1)[1]
            if uid not in USERS:
                return {"__tolerated__": 404}
            return {"primaryEmail": USERS[uid], "suspended": uid == "users/9"}
        path, _, query = url.partition("?")
        name = path.split("/v1/", 1)[1]
        if method == "GET" and "filter=" in query:
            q = urllib.parse.parse_qs(query)
            thread = q["filter"][0].split('"')[1]
            return {"messages": self.thread(thread)}
        if method == "GET":
            return self.msgs[name]
        if method == "POST":
            self.n += 1
            new = f"{SP}/messages/TGT.N{self.n}"
            uid = EMAIL_TO_UID[token.split(":", 1)[1]]
            self.msgs[new] = {"name": new, "sender": {"name": uid, "type": "HUMAN"},
                              "text": body["text"], "createTime": f"9{self.n}",
                              "thread": {"name": body["thread"]["name"]}}
            if self.after_post:
                self.after_post(self)
            return {"name": new}
        if method == "DELETE":
            del self.msgs[name]
            return {}
        raise AssertionError(f"unexpected {method} {url}")


class Args:
    def __init__(self, yes=False, expect=None, dry_run=False, sources=(SRC,), extra=()):
        self.target = TARGET
        self.from_thread = list(sources)
        self.message = list(extra)
        self.yes = yes
        self.expect = expect
        self.dry_run = dry_run


def setup(monkeypatch, msgs, chat=None):
    space = Space(msgs)
    monkeypatch.setattr(chat_post, "CHAT", chat or {"dwd_subject": "op@example.com",
                                                    "move_sa_secret": "acme-move-key",
                                                    "move_sa_project": "proj-j",
                                                    "admin_sa_secret": "other-key"})
    loaded = []
    monkeypatch.setattr(chat_post, "_load_sa_key", lambda s, p=None: loaded.append((s, p)) or {})
    monkeypatch.setattr(chat_post, "_mint", lambda key, scopes, subject: f"TOK:{subject}")
    monkeypatch.setattr(chat_post, "_http", space.http)
    space.loaded = loaded
    return space


def base_msgs():
    return [
        msg(f"{SP}/messages/TGT.TGT", "users/1", "opener", "01"),
        msg(f"{SP}/messages/SRC.SRC", "users/2", "question", "02"),
        msg(f"{SP}/messages/SRC.R1", "users/3", "Hi @Ann answer", "03",
            annotations=[{"type": "USER_MENTION", "startIndex": 3, "length": 4,
                          "userMention": {"user": {"name": "users/2"}}}],
            attachment=[{"source": "DRIVE_FILE", "driveDataRef": {"driveFileId": "F1"}}]),
    ]


def writes(space):
    return [c for c in space.calls if c[0] in ("POST", "DELETE")]


def test_dry_run_makes_no_network_call(monkeypatch, capsys):
    space = setup(monkeypatch, base_msgs())
    chat_post.cmd_move_into_thread(Args(dry_run=True, yes=True, expect=2))
    out = capsys.readouterr().out
    assert "DRY-RUN" in out and "acme-move-key" in out
    assert space.calls == [] and space.loaded == []


def test_preview_writes_nothing_and_names_the_key(monkeypatch, capsys):
    space = setup(monkeypatch, base_msgs())
    chat_post.cmd_move_into_thread(Args())
    out = capsys.readouterr().out
    assert "WOULD MOVE 2 message(s)" in out and "--expect 2" in out
    assert "Key: acme-move-key" in out and "ann@example.com" in out
    assert writes(space) == []
    assert space.loaded == [("acme-move-key", "proj-j")]


def test_falls_back_to_admin_key(monkeypatch, capsys):
    space = setup(monkeypatch, base_msgs(), chat={"dwd_subject": "op@example.com",
                                                  "admin_sa_secret": "admin-key",
                                                  "admin_sa_project": "proj-a"})
    chat_post.cmd_move_into_thread(Args())
    assert space.loaded == [("admin-key", "proj-a")]


def test_wrong_expect_changes_nothing(monkeypatch, capsys):
    space = setup(monkeypatch, base_msgs())
    with pytest.raises(SystemExit) as e:
        chat_post.cmd_move_into_thread(Args(yes=True, expect=3))
    assert e.value.code == 3
    assert writes(space) == []


def test_happy_path_posts_as_authors_in_order_then_deletes(monkeypatch, capsys):
    space = setup(monkeypatch, base_msgs())
    chat_post.cmd_move_into_thread(Args(yes=True, expect=2))
    out = capsys.readouterr().out
    posts = [c for c in space.calls if c[0] == "POST"]
    assert [c[2] for c in posts] == ["TOK:ann@example.com", "TOK:bob@example.com"]
    assert all("REPLY_MESSAGE_OR_FAIL" in c[1] and c[3]["thread"]["name"] == TARGET for c in posts)
    assert posts[1][3]["text"] == "Hi <users/2> answer\nhttps://drive.google.com/open?id=F1"
    deletes = [c for c in space.calls if c[0] == "DELETE"]
    assert [c[1].rsplit("/", 1)[1] for c in deletes] == ["SRC.R1", "SRC.SRC"]
    assert [c[2] for c in deletes] == ["TOK:bob@example.com", "TOK:ann@example.com"]
    assert space.thread(SRC) == [] and len(space.thread(TARGET)) == 3
    assert "MOVED 2 message(s)" in out


def test_source_edit_mid_run_deletes_nothing(monkeypatch, capsys):
    space = setup(monkeypatch, base_msgs())

    def edit_source(s):
        if s.n == 2:
            m = s.msgs[f"{SP}/messages/SRC.SRC"]
            m["text"] = "edited question"
            m["lastUpdateTime"] = "2026-12-10T00:01:00Z"

    space.after_post = edit_source
    with pytest.raises(SystemExit) as e:
        chat_post.cmd_move_into_thread(Args(yes=True, expect=2))
    assert e.value.code == 3
    assert not any(c[0] == "DELETE" for c in space.calls)
    assert space.msgs[f"{SP}/messages/SRC.SRC"]["text"] == "edited question"
    err = capsys.readouterr().err
    assert "sources changed" in err and "No original was deleted" in err


def test_source_change_mid_run_deletes_nothing(monkeypatch, capsys):
    space = setup(monkeypatch, base_msgs())

    def late_reply(s):
        if s.n == 2:
            s.msgs[f"{SP}/messages/SRC.LATE"] = msg(f"{SP}/messages/SRC.LATE", "users/2", "late", "04")

    space.after_post = late_reply
    with pytest.raises(SystemExit) as e:
        chat_post.cmd_move_into_thread(Args(yes=True, expect=2))
    assert e.value.code == 3
    assert not any(c[0] == "DELETE" for c in space.calls)
    err = capsys.readouterr().err
    assert "sources changed" in err and "No original was deleted" in err


def test_rerun_skips_copies_already_posted(monkeypatch, capsys):
    msgs = base_msgs() + [msg(f"{SP}/messages/TGT.OLD", "users/2", "question", "05")]
    space = setup(monkeypatch, msgs)
    chat_post.cmd_move_into_thread(Args(yes=True, expect=2))
    posts = [c for c in space.calls if c[0] == "POST"]
    assert [c[2] for c in posts] == ["TOK:bob@example.com"]
    assert "already copied" in capsys.readouterr().out
    assert space.thread(SRC) == []


def test_uploaded_attachment_is_refused_before_any_write(monkeypatch):
    msgs = base_msgs()
    msgs[1]["attachment"] = [{"source": "UPLOADED_CONTENT", "contentName": "a.png"}]
    space = setup(monkeypatch, msgs)
    with pytest.raises(SystemExit) as e:
        chat_post.cmd_move_into_thread(Args(yes=True, expect=2))
    assert "not a Drive file" in str(e.value)
    assert writes(space) == []


def test_app_sender_is_refused(monkeypatch):
    msgs = base_msgs()
    msgs[1]["sender"] = {"name": "users/77", "type": "BOT"}
    space = setup(monkeypatch, msgs)
    with pytest.raises(SystemExit) as e:
        chat_post.cmd_move_into_thread(Args(yes=True, expect=2))
    assert "not a person" in str(e.value)
    assert writes(space) == []


def test_read_back_mismatch_stops_before_any_delete(monkeypatch, capsys):
    space = setup(monkeypatch, base_msgs())
    real = space.http

    def wrong_thread(method, url, token, body=None, tolerate=()):
        r = real(method, url, token, body, tolerate)
        if method == "GET" and "/messages/TGT.N1" in url:
            return dict(r, thread={"name": f"{SP}/threads/ELSEWHERE"})
        return r

    monkeypatch.setattr(chat_post, "_http", wrong_thread)
    with pytest.raises(SystemExit) as e:
        chat_post.cmd_move_into_thread(Args(yes=True, expect=2))
    assert e.value.code == 1
    assert not any(c[0] == "DELETE" for c in space.calls)
    assert "did not read back" in capsys.readouterr().err


def test_rejects_source_in_another_space(monkeypatch):
    space = setup(monkeypatch, base_msgs())
    with pytest.raises(SystemExit) as e:
        chat_post.cmd_move_into_thread(Args(sources=("spaces/OTHER/threads/X",)))
    assert "another thread in spaces/S" in str(e.value)
    assert space.calls == []


def test_extra_message_is_moved_too(monkeypatch, capsys):
    msgs = base_msgs() + [msg(f"{SP}/messages/OH.OH", "users/3", "Oh fun", "025")]
    space = setup(monkeypatch, msgs)
    chat_post.cmd_move_into_thread(Args(extra=(f"{SP}/messages/OH.OH",)))
    out = capsys.readouterr().out
    assert "WOULD MOVE 3 message(s)" in out
    lines = [line for line in out.splitlines() if line.strip()[:2] in ("1.", "2.", "3.")]
    assert "Oh fun" in lines[1]  # oldest first: question (02), Oh fun (025), answer (03)
    assert writes(space) == []


def test_older_identical_message_in_target_is_not_taken_for_a_copy(monkeypatch, capsys):
    # The same author said "question" in the target BEFORE the source conversation.
    msgs = base_msgs() + [msg(f"{SP}/messages/TGT.EARLY", "users/2", "question", "015")]
    space = setup(monkeypatch, msgs)
    chat_post.cmd_move_into_thread(Args(yes=True, expect=2))
    posts = [c for c in space.calls if c[0] == "POST"]
    assert [c[2] for c in posts] == ["TOK:ann@example.com", "TOK:bob@example.com"]
    assert "already copied" not in capsys.readouterr().out
    assert space.thread(SRC) == []


def test_one_copy_covers_only_one_of_two_identical_originals(monkeypatch, capsys):
    msgs = base_msgs() + [
        msg(f"{SP}/messages/SRC.DUP", "users/2", "question", "035"),
        msg(f"{SP}/messages/TGT.C1", "users/2", "question", "05"),
    ]
    space = setup(monkeypatch, msgs)
    chat_post.cmd_move_into_thread(Args(yes=True, expect=3))
    posts = [c for c in space.calls if c[0] == "POST"]
    # One "question" reuses the copy; the other is posted, with the answer.
    assert sorted(c[2] for c in posts) == ["TOK:ann@example.com", "TOK:bob@example.com"]
    assert capsys.readouterr().out.count("SKIP (already copied)") == 1
    assert space.thread(SRC) == []


def test_rerun_after_a_late_reply_stop_does_not_duplicate(monkeypatch, capsys):
    space = setup(monkeypatch, base_msgs())

    def late_reply(s):
        # A reply lands after both copies, newer than them.
        if s.n == 2 and f"{SP}/messages/SRC.LATE" not in s.msgs:
            s.msgs[f"{SP}/messages/SRC.LATE"] = msg(f"{SP}/messages/SRC.LATE", "users/2", "late", "99")

    space.after_post = late_reply
    with pytest.raises(SystemExit) as e:
        chat_post.cmd_move_into_thread(Args(yes=True, expect=2))
    assert e.value.code == 3
    space.after_post = None
    space.calls.clear()
    capsys.readouterr()
    # The fake renders the re-posted mention text verbatim, so the copies match on re-run.
    chat_post.cmd_move_into_thread(Args(yes=True, expect=3))
    posts = [c for c in space.calls if c[0] == "POST"]
    assert len(posts) == 1 and posts[0][3]["text"] == "late"
    assert capsys.readouterr().out.count("SKIP (already copied)") == 2
    assert space.thread(SRC) == []


FMT = "*1. Service health*\nall _good_ <users/2>"


def fmt_msgs():
    return [
        msg(f"{SP}/messages/TGT.TGT", "users/1", "opener", "01"),
        msg(f"{SP}/messages/SRC.SRC", "users/3", "1. Service health\nall good @Ann", "02",
            formattedText=FMT,
            annotations=[{"type": "USER_MENTION", "startIndex": 27, "length": 4,
                          "userMention": {"user": {"name": "users/2"}}}]),
    ]


def test_formatting_and_live_mention_are_kept(monkeypatch, capsys):
    space = setup(monkeypatch, fmt_msgs())
    chat_post.cmd_move_into_thread(Args(yes=True, expect=1))
    posts = [c for c in space.calls if c[0] == "POST"]
    assert len(posts) == 1 and posts[0][3]["text"] == FMT
    assert "<users/2>" in posts[0][3]["text"]


def test_falls_back_to_text_and_annotations_without_formatted_text(monkeypatch, capsys):
    msgs = fmt_msgs()
    del msgs[1]["formattedText"]
    msgs[1]["text"] = "Hi @Ann"
    msgs[1]["annotations"][0].update(startIndex=3, length=4)
    space = setup(monkeypatch, msgs)
    chat_post.cmd_move_into_thread(Args(yes=True, expect=1))
    posts = [c for c in space.calls if c[0] == "POST"]
    assert posts[0][3]["text"] == "Hi <users/2>"


def test_copy_posted_by_old_version_is_still_detected(monkeypatch, capsys):
    # An old run posted the plain text (no asterisks); a re-run must not post it again.
    old_copy = msg(f"{SP}/messages/TGT.OLDFMT", "users/3",
                   "1. Service health\nall good <users/2>", "05")
    space = setup(monkeypatch, fmt_msgs() + [old_copy])
    chat_post.cmd_move_into_thread(Args(yes=True, expect=1))
    assert [c for c in space.calls if c[0] == "POST"] == []
    assert "already copied" in capsys.readouterr().out


def test_empty_text_target_message_is_not_taken_for_a_copy(monkeypatch, capsys):
    # A text-less message (upload or card) by the same author must not match an original whose
    # plain `text` is empty: the empty form never counts.
    msgs = fmt_msgs()
    msgs[1]["text"] = ""
    msgs[1]["annotations"] = []
    blank = msg(f"{SP}/messages/TGT.BLANK", "users/3", "", "05")
    space = setup(monkeypatch, msgs + [blank])
    chat_post.cmd_move_into_thread(Args(yes=True, expect=1))
    assert len([c for c in space.calls if c[0] == "POST"]) == 1


def test_copy_in_new_format_is_detected(monkeypatch, capsys):
    new_copy = msg(f"{SP}/messages/TGT.NEWFMT", "users/3", "plain render", "05", formattedText=FMT)
    space = setup(monkeypatch, fmt_msgs() + [new_copy])
    chat_post.cmd_move_into_thread(Args(yes=True, expect=1))
    assert [c for c in space.calls if c[0] == "POST"] == []
    assert "already copied" in capsys.readouterr().out
