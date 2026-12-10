#!/usr/bin/env python3
"""--attach on post and reply: identity and file checks before any token or network call, the MIME
sniff, a dry-run that uploads nothing, upload-then-post order, and an upload failure that posts nothing.
No real network: the conftest blocks it, and each real-run test fakes urlopen."""
import importlib.util
import io
import json
import pathlib
import sys
import urllib.error
import urllib.request

import pytest

MOD_PATH = pathlib.Path(__file__).resolve().parents[1] / "chat-post.py"
_spec = importlib.util.spec_from_file_location("chat_post", MOD_PATH)
chat_post = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chat_post)

SPACE = "spaces/S"
THREAD = "spaces/S/threads/T"
ME = "users/111"
TOKEN = "ya29.SECRET-TOKEN-XYZ"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


def _png(tmp_path, name="shot.png", data=PNG):
    f = tmp_path / name
    f.write_bytes(data)
    return f


def _run(monkeypatch, *argv):
    monkeypatch.setattr(chat_post, "CHAT", {"self_user_id": ME})
    monkeypatch.setattr(sys, "argv", ["chat-post.py", *argv])
    chat_post.main()


def _no_token(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("a token was minted")
    for name in ("self_write_token", "bot_write_token", "user_write_token", "read_token"):
        monkeypatch.setattr(chat_post, name, boom)


@pytest.mark.parametrize("cmd, target, identity", [
    ("post", SPACE, "bot"), ("post", SPACE, "user"), ("reply", THREAD, "bot"), ("reply", THREAD, "user")])
def test_attach_refused_for_any_identity_but_self(monkeypatch, capsys, tmp_path, cmd, target, identity):
    _no_token(monkeypatch)
    with pytest.raises(SystemExit) as e:
        _run(monkeypatch, cmd, target, "hi", "--identity", identity, "--attach", str(_png(tmp_path)))
    assert e.value.code == 2
    assert "--identity self" in capsys.readouterr().err


@pytest.mark.parametrize("make", ["missing", "dir", "empty", "huge"])
def test_bad_files_refused_before_any_token(monkeypatch, capsys, tmp_path, make):
    _no_token(monkeypatch)
    if make == "missing":
        path = tmp_path / "nope.png"
    elif make == "dir":
        path = tmp_path
    elif make == "empty":
        path = _png(tmp_path, data=b"")
    else:
        path = _png(tmp_path)
        monkeypatch.setattr(chat_post, "ATTACH_MAX_BYTES", len(PNG) - 1)
    with pytest.raises(SystemExit) as e:
        _run(monkeypatch, "post", SPACE, "--identity", "self", "--attach", str(path))
    assert e.value.code == 2
    assert "REFUSED" in capsys.readouterr().err


def test_two_files_refused(monkeypatch, capsys, tmp_path):
    _no_token(monkeypatch)
    with pytest.raises(SystemExit) as e:
        _run(monkeypatch, "post", SPACE, "--identity", "self", "--attach", str(_png(tmp_path)),
             "--attach", str(_png(tmp_path, name="b.png")))
    assert e.value.code == 2 and "one file" in capsys.readouterr().err


def test_draft_first_gate_applies_to_attach(monkeypatch, capsys, tmp_path):
    _no_token(monkeypatch)
    monkeypatch.setattr(chat_post, "CONFIG", {"write_defaults": {"post_mode": "draft-first"}})
    with pytest.raises(SystemExit) as e:
        _run(monkeypatch, "post", SPACE, "--identity", "self", "--attach", str(_png(tmp_path)))
    assert "--approved" in str(e.value.code)  # stopped by the gate, before any token


@pytest.mark.parametrize("head, name, mime", [
    (PNG, "x.bin", "image/png"),
    (b"\xff\xd8\xff\xe0rest", "x.bin", "image/jpeg"),
    (b"GIF89a....", "x.png", "image/gif"),      # bytes win over a wrong extension
    (b"%PDF-1.7", "x", "application/pdf"),
    (b"PK\x03\x04", "x", "application/zip"),
    (b"plain words", "notes.txt", "text/plain"),  # no magic: falls back to the name
])
def test_sniff_mime(head, name, mime):
    assert chat_post.sniff_mime(name, head) == mime


def test_unknown_type_refused(monkeypatch, capsys, tmp_path):
    _no_token(monkeypatch)
    f = _png(tmp_path, name="blob.unknownext", data=b"\x01\x02\x03")
    assert chat_post.sniff_mime(str(f), b"\x01\x02\x03") is None
    with pytest.raises(SystemExit) as e:
        _run(monkeypatch, "post", SPACE, "--identity", "self", "--attach", str(f))
    assert e.value.code == 2 and "cannot tell the type" in capsys.readouterr().err


@pytest.mark.parametrize("argv, thread", [
    (["post", SPACE], None), (["reply", THREAD, "see this"], THREAD)])
def test_dry_run_prints_payload_and_makes_no_call(monkeypatch, capsys, tmp_path, argv, thread):
    _no_token(monkeypatch)  # the conftest also blocks urlopen
    _run(monkeypatch, *argv, "--identity", "self", "--attach", str(_png(tmp_path)), "--dry-run")
    head, body = capsys.readouterr().out.split("\n", 1)
    body = json.loads(body)
    assert head.startswith("DRY-RUN")
    assert body["attachment"] == [{"upload": {"filename": "shot.png", "contentType": "image/png",
                                              "sizeBytes": len(PNG)}}]
    if thread:
        assert body["thread"] == {"name": thread} and body["text"] == "see this"
    else:
        assert "text" not in body  # the attachment alone may post


def test_opener_guard_still_applies_to_attach_text(monkeypatch, capsys, tmp_path):
    _no_token(monkeypatch)
    with pytest.raises(SystemExit) as e:
        _run(monkeypatch, "post", SPACE, "hi <users/222>", "--identity", "self",
             "--attach", str(_png(tmp_path)), "--dry-run")
    assert e.value.code == 2


class _Resp:
    def __init__(self, obj):
        self._raw = json.dumps(obj).encode()

    def read(self):
        return self._raw


def _fake_net(monkeypatch, upload_error=None):
    calls = []

    def opener(req, timeout=None):
        calls.append(req)
        if "/upload/" in req.full_url:
            if upload_error:
                raise upload_error
            assert b"Content-Type: image/png" in req.data and PNG in req.data
            return _Resp({"attachmentDataRef": {"resourceName": "R"}})
        return _Resp({"name": "spaces/S/messages/T.M", "sender": {"name": ME},
                      "thread": {"name": THREAD}})

    monkeypatch.setattr(urllib.request, "urlopen", opener)
    monkeypatch.setattr(chat_post, "self_write_token", lambda: TOKEN)
    return calls


@pytest.mark.parametrize("argv", [["post", SPACE, "look"], ["reply", THREAD, "look"], ["post", SPACE], ["reply", THREAD]])
def test_upload_then_post(monkeypatch, capsys, tmp_path, argv):
    calls = _fake_net(monkeypatch)
    _run(monkeypatch, *argv, "--identity", "self", "--attach", str(_png(tmp_path)))
    posts = [c for c in calls if c.get_method() == "POST"]
    assert [("/upload/" in c.full_url) for c in posts] == [True, False]
    assert posts[0].full_url.endswith(f"{SPACE}/attachments:upload?uploadType=multipart")
    sent = json.loads(posts[1].data)
    assert sent["attachment"] == [{"attachmentDataRef": {"resourceName": "R"}}]
    assert sent.get("text") == (argv[2] if len(argv) > 2 else None)  # no text key on an attachment-only post
    if argv[0] == "reply":
        assert sent["thread"] == {"name": THREAD} and "REPLY_MESSAGE_OR_FAIL" in posts[1].full_url
    assert "Posted: spaces/S/messages/T.M" in capsys.readouterr().out


@pytest.mark.parametrize("err", [
    urllib.error.HTTPError("u", 403, "x", {}, io.BytesIO(b'{"error":{"status":"PERMISSION_DENIED","message":"bad ya29.SECRET-TOKEN-XYZ"}}')),
    TimeoutError()])
def test_upload_failure_posts_nothing(monkeypatch, capsys, tmp_path, err):
    calls = _fake_net(monkeypatch, upload_error=err)
    with pytest.raises(SystemExit) as e:
        _run(monkeypatch, "post", SPACE, "--identity", "self", "--attach", str(_png(tmp_path)))
    assert e.value.code == 1
    assert len(calls) == 1 and "/upload/" in calls[0].full_url
    err_out = capsys.readouterr().err
    assert "Nothing posted; safe to re-run" in err_out and TOKEN not in err_out


@pytest.mark.parametrize("cmd, target, hint", [
    ("reply", THREAD, f"read-thread {THREAD}"), ("post", SPACE, f"list {SPACE}")])
def test_post_failure_after_upload_says_it_may_have_landed(monkeypatch, capsys, tmp_path, cmd, target, hint):
    calls = _fake_net(monkeypatch)
    real = urllib.request.urlopen

    def opener(req, timeout=None):
        if "/upload/" not in req.full_url:
            calls.append(req)
            raise TimeoutError()
        return real(req, timeout)

    monkeypatch.setattr(urllib.request, "urlopen", opener)
    with pytest.raises(SystemExit) as e:
        _run(monkeypatch, cmd, target, "--identity", "self", "--attach", str(_png(tmp_path)))
    assert e.value.code == 1
    err = capsys.readouterr().err
    assert "may have landed" in err and hint in err
