"""Body files and stdin are read as UTF-8, whatever the locale default is.

On Windows, append_description.py previously opened its HTML file with no
encoding so Python used cp1252, corrupting non-ASCII characters (such as emoji) as mojibake.
No network: _asana.request is faked. To make the test fail on the old code on ANY
platform, `windows_locale` makes a text-mode open() with no encoding use cp1252.
"""
import builtins
import io
import json
import sys

import pytest

import _asana
import append_description
import create_task
import edit_comment
import post_comment

PIN = "\U0001F4CC"   # pushpin
LINK = "\U0001F517"  # link
BODY = f"<strong>{PIN} Status</strong>\n{LINK} <a href=\"https://example.com\">doc</a> café"
GID = "1210000000000003"


@pytest.fixture
def windows_locale(monkeypatch):
    """A text-mode open() with no encoding behaves as on Windows: cp1252."""
    real_open = builtins.open

    def fake_open(file, mode="r", buffering=-1, encoding=None, *args, **kwargs):
        if "b" not in mode and encoding is None:
            encoding = "cp1252"
        return real_open(file, mode, buffering, encoding, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", fake_open)


@pytest.fixture
def html_file(tmp_path):
    path = tmp_path / "body.html"
    path.write_bytes(BODY.encode("utf-8"))
    return str(path)


def _stdin_utf8(monkeypatch, text):
    class FakeStdin:
        buffer = io.BytesIO(text.encode("utf-8"))

    monkeypatch.setattr(sys, "stdin", FakeStdin())


def test_the_fixture_really_breaks_a_bare_open(windows_locale, html_file):
    with open(html_file) as handle:  # the old code path
        assert PIN not in handle.read()


def test_read_text_file_is_utf8_even_on_a_cp1252_locale(windows_locale, html_file):
    assert _asana.read_text_file(html_file) == BODY


def test_read_text_file_drops_a_byte_order_mark(tmp_path):
    path = tmp_path / "bom.html"
    path.write_bytes(b"\xef\xbb\xbf" + BODY.encode("utf-8"))
    assert _asana.read_text_file(str(path)) == BODY


def test_read_stdin_text_is_utf8(monkeypatch):
    _stdin_utf8(monkeypatch, BODY)
    assert _asana.read_stdin_text() == BODY


def test_read_stdin_text_falls_back_without_a_buffer(monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO(BODY))
    assert _asana.read_stdin_text() == BODY


def test_append_description_sends_the_exact_characters(windows_locale, monkeypatch, html_file):
    calls = []

    def fake_request(method, path, token, data=None, params=None):
        calls.append((method, data))
        return {"data": {"html_notes": ""}}

    monkeypatch.setattr(_asana, "AGENT_USER_GIDS", ["1"])
    monkeypatch.setattr(_asana, "request", lambda m, p, t, **k: {"data": {"gid": "1", "name": "Agent"}})
    monkeypatch.setattr(append_description, "request", fake_request)
    monkeypatch.setattr(append_description, "fetch_token", lambda *a, **k: "TOK")
    monkeypatch.setattr(sys, "argv", ["append_description.py", GID, "--html-file", html_file])
    append_description.main()
    put = [d for m, d in calls if m == "PUT"][0]
    assert put["data"]["html_notes"] == f"<body>{BODY}</body>"
    assert "ðŸ" not in put["data"]["html_notes"]  # no mojibake


def test_append_description_stdin_sends_the_exact_characters(monkeypatch):
    calls = []
    monkeypatch.setattr(_asana, "AGENT_USER_GIDS", ["1"])
    monkeypatch.setattr(_asana, "request", lambda m, p, t, **k: {"data": {"gid": "1", "name": "Agent"}})
    monkeypatch.setattr(append_description, "request",
                        lambda m, p, t, data=None, params=None:
                        calls.append((m, data)) or {"data": {"html_notes": ""}})
    monkeypatch.setattr(append_description, "fetch_token", lambda *a, **k: "TOK")
    _stdin_utf8(monkeypatch, BODY)
    monkeypatch.setattr(sys, "argv", ["append_description.py", GID, "--html-stdin"])
    append_description.main()
    put = [d for m, d in calls if m == "PUT"][0]
    assert put["data"]["html_notes"] == f"<body>{BODY}</body>"


def test_post_comment_sends_the_exact_characters(windows_locale, monkeypatch, html_file):
    calls = []

    def fake_request(method, path, token, data=None, params=None):
        calls.append((method, data))
        return {"data": {"gid": "555", "name": "T"}}

    monkeypatch.setattr(_asana, "AGENT_USER_GIDS", ["1"])
    monkeypatch.setattr(_asana, "request", lambda m, p, t, **k: {"data": {"gid": "1", "name": "Agent"}})
    monkeypatch.setattr(post_comment, "request", fake_request)
    monkeypatch.setattr(post_comment, "fetch_token", lambda *a, **k: "TOK")
    monkeypatch.setattr(sys, "argv", ["post_comment.py", GID, "--html-file", html_file])
    post_comment.main()
    post = [d for m, d in calls if m == "POST"][0]
    assert post["data"]["html_text"] == f"<body>{BODY}</body>"


def test_post_comment_stdin_sends_the_exact_characters(monkeypatch):
    calls = []
    monkeypatch.setattr(_asana, "AGENT_USER_GIDS", ["1"])
    monkeypatch.setattr(_asana, "request", lambda m, p, t, **k: {"data": {"gid": "1", "name": "Agent"}})
    monkeypatch.setattr(post_comment, "request",
                        lambda m, p, t, data=None, params=None:
                        calls.append((m, data)) or {"data": {"gid": "555", "name": "T"}})
    monkeypatch.setattr(post_comment, "fetch_token", lambda *a, **k: "TOK")
    _stdin_utf8(monkeypatch, BODY)
    monkeypatch.setattr(sys, "argv", ["post_comment.py", GID, "--html-stdin"])
    post_comment.main()
    post = [d for m, d in calls if m == "POST"][0]
    assert post["data"]["html_text"] == f"<body>{BODY}</body>"


def test_edit_comment_sends_the_exact_characters(windows_locale, monkeypatch, html_file):
    calls = []

    def fake_request(method, path, token, data=None, params=None):
        calls.append((method, path, data))
        if path == "/users/me":
            return {"data": {"gid": "1", "name": "Me"}}
        if method == "GET" and path.startswith("/stories/"):
            return {"data": {"resource_subtype": "comment_added", "created_by": {"gid": "1"},
                             "target": {"gid": GID, "name": "T"}, "html_text": "<body>x</body>"}}
        return {"data": {}}

    monkeypatch.setattr(_asana, "AGENT_USER_GIDS", ["1"])
    monkeypatch.setattr(_asana, "request", lambda m, p, t, **k: {"data": {"gid": "1", "name": "Me"}})
    monkeypatch.setattr(edit_comment, "request", fake_request)
    monkeypatch.setattr(edit_comment, "fetch_token", lambda *a, **k: "TOK")
    monkeypatch.setattr(sys, "argv", ["edit_comment.py", "777", "--html-file", html_file])
    edit_comment.main()
    put = [d for m, p, d in calls if m == "PUT"][0]
    assert put["data"]["html_text"] == f"<body>{BODY}</body>"


def test_create_task_html_notes_file_sends_the_exact_characters(windows_locale, monkeypatch,
                                                                 capsys, html_file):
    monkeypatch.setattr(sys, "argv", ["create_task.py", "--parent", "parent-1", "--name", "Sub",
                                      "--html-notes-file", html_file, "--dry-run"])
    create_task.main()
    data = json.loads(capsys.readouterr().out)["data"]
    assert data["html_notes"] == f"<body>{BODY}</body>"


def test_create_task_notes_file_sends_the_exact_characters(windows_locale, monkeypatch,
                                                            capsys, tmp_path):
    path = tmp_path / "notes.txt"
    path.write_bytes(f"{PIN} plain note".encode("utf-8"))
    monkeypatch.setattr(sys, "argv", ["create_task.py", "--parent", "parent-1", "--name", "Sub",
                                      "--notes-file", str(path), "--dry-run"])
    create_task.main()
    assert json.loads(capsys.readouterr().out)["data"]["notes"] == f"{PIN} plain note"


def test_create_task_bad_utf8_notes_file_is_refused_not_a_traceback(monkeypatch, tmp_path):
    path = tmp_path / "bad.txt"
    path.write_bytes(b"\xff\xfe\xfa not utf8")
    with pytest.raises(SystemExit) as exc:
        create_task.read_file_body_or_exit(str(path), "--notes-file")
    assert exc.value.code == 2


def test_use_utf8_streams_survives_a_cp1252_console(monkeypatch):
    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding="cp1252", errors="strict")
    monkeypatch.setattr(sys, "stdout", stream)
    with pytest.raises(UnicodeEncodeError):
        stream.write(PIN)
    _asana.use_utf8_streams()
    print(f"Cross-posted: {PIN} Project")  # must not raise after a successful write
    stream.flush()
    assert PIN in raw.getvalue().decode("utf-8")


def test_use_utf8_streams_ignores_a_stream_without_reconfigure(monkeypatch):
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    _asana.use_utf8_streams()  # no error


def test_attach_file_body_file_is_utf8_on_a_cp1252_locale(monkeypatch, html_file):
    import argparse
    import io as io_module

    import attach_file

    real_open = io_module.open

    def fake_open(file, mode="r", buffering=-1, encoding=None, *args, **kwargs):
        if "b" not in mode and encoding in (None, "locale"):  # pathlib passes "locale"
            encoding = "cp1252"
        return real_open(file, mode, buffering, encoding, *args, **kwargs)

    monkeypatch.setattr(io_module, "open", fake_open)
    monkeypatch.setattr(builtins, "open", fake_open)
    body = attach_file.read_body(argparse.Namespace(body_file=html_file))
    assert PIN in body and "café" in body


def test_create_task_bad_utf8_html_notes_file_is_refused_through_main(monkeypatch, tmp_path):
    path = tmp_path / "bad.html"
    path.write_bytes(b"\xff\xfe\xfa not utf8")
    monkeypatch.setattr(sys, "argv", ["create_task.py", "--parent", "parent-1", "--name", "Sub",
                                      "--html-notes-file", str(path), "--dry-run"])
    with pytest.raises(SystemExit) as exc:
        create_task.main()
    assert exc.value.code == 2
