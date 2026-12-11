"""delete_comment.py: delete the token owner's own comment. No network; request is faked."""
import io
import sys
import urllib.error

import pytest

import delete_comment as dc

TASK = "1210000000000003"
STORY = "1210000000000099"
ME = "900"


def http_error(code):
    return urllib.error.HTTPError("https://app.asana.com", code, "err", {}, io.BytesIO(b""))


class FakeAsana:
    """One story on one task. `delete_mode`: 'ok' removes it, 'lost' removes it and
    raises, 'fail' raises and keeps it, 'noop' keeps it. `read_back` = 'error'
    makes the read-back raise a non-HTTP error; an int raises that HTTP code."""

    def __init__(self, author=ME, subtype="comment_added", delete_mode="ok", read_back=None):
        self.story = {"gid": STORY, "resource_subtype": subtype,
                      "created_by": {"gid": author, "name": "Author"},
                      "target": {"gid": TASK, "name": "A task"}, "text": "the old comment"}
        self.exists = True
        self.delete_mode = delete_mode
        self.read_back = read_back
        self.calls = []

    def __call__(self, method, path, token, data=None, params=None):
        self.calls.append((method, path))
        if path == "/users/me":
            return {"data": {"gid": ME, "name": "Agent"}}
        assert path == f"/stories/{STORY}"
        if method == "DELETE":
            if self.delete_mode in ("ok", "lost"):
                self.exists = False
            if self.delete_mode == "lost":
                raise TimeoutError("reply lost")
            if self.delete_mode == "fail":
                raise RuntimeError("HTTP 403 DELETE")
            return {"data": {}}
        deletes = [c for c in self.calls if c[0] == "DELETE"]
        if deletes and self.read_back == "error":
            raise RuntimeError("read-back boom")
        if deletes and isinstance(self.read_back, int):
            raise http_error(self.read_back)
        if not self.exists:
            raise http_error(404)
        return {"data": self.story}

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]


@pytest.fixture
def run(monkeypatch, capsys):
    def _run(fake, argv):
        monkeypatch.setattr(dc, "fetch_token", lambda **k: "TOK")
        monkeypatch.setattr(dc, "request", fake)
        code = 0
        try:
            dc.main(argv)
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
            if isinstance(exc.code, str):
                print(exc.code, file=sys.stderr)
        out = capsys.readouterr()
        return out.out, out.err, code
    return _run


def test_passes_token_options(monkeypatch, capsys):
    tokens = []
    monkeypatch.setattr(dc, "fetch_token", lambda **k: tokens.append(k) or "TOK")
    monkeypatch.setattr(dc, "request", FakeAsana())
    dc.main([STORY, "--token-secret", "sec", "--token-project", "prj", "--dry-run"])
    assert tokens == [{"secret_name": "sec", "project": "prj"}]


def test_deletes_own_comment_and_reads_back_404(run):
    fake = FakeAsana()
    out, _, code = run(fake, [STORY])
    assert code == 0 and out.splitlines()[0] == f"DELETED {STORY}"
    assert TASK in out
    assert fake.writes() == [("DELETE", f"/stories/{STORY}")]


def test_dry_run_prints_text_and_writes_nothing(run):
    fake = FakeAsana()
    out, _, code = run(fake, [STORY, "--dry-run"])
    assert code == 0 and "the old comment" in out and "DRY RUN" in out
    assert fake.writes() == []


def test_refuses_another_authors_comment(run):
    fake = FakeAsana(author="111")
    out, err, code = run(fake, [STORY])
    assert code != 0 and "refusing to delete" in err and "DELETED" not in out
    assert fake.writes() == []


def test_refuses_a_system_story(run):
    fake = FakeAsana(subtype="assigned")
    _, err, code = run(fake, [STORY])
    assert code != 0 and "not a comment" in err
    assert fake.writes() == []


def test_refuses_a_non_numeric_story(run):
    fake = FakeAsana()
    _, err, code = run(fake, ["not-a-gid"])
    assert code != 0 and "not a story gid" in err
    assert fake.calls == []


def test_delete_error_and_story_still_there_is_failed(run):
    fake = FakeAsana(delete_mode="fail")
    out, err, code = run(fake, [STORY])
    assert code == 1 and out.strip() == f"FAILED {STORY}"
    assert "HTTP 403" in err and "still on the task" in err


def test_delete_sent_but_story_still_there_is_failed(run):
    fake = FakeAsana(delete_mode="noop")
    out, err, code = run(fake, [STORY])
    assert code == 1 and out.strip() == f"FAILED {STORY}"
    assert "was sent but the comment is still on the task" in err


def test_lost_reply_that_landed_reads_back_as_deleted(run):
    fake = FakeAsana(delete_mode="lost")
    out, err, code = run(fake, [STORY])
    assert code == 0 and out.splitlines()[0] == f"DELETED {STORY}"
    assert "reply lost" in err


def test_read_back_error_is_failed_not_deleted(run):
    fake = FakeAsana(read_back="error")
    out, err, code = run(fake, [STORY])
    assert code == 1 and out.strip() == f"FAILED {STORY}"
    assert "read-back failed" in err


def test_story_already_gone_is_a_clean_refusal(run):
    fake = FakeAsana()
    fake.exists = False
    out, err, code = run(fake, [STORY])
    assert code != 0 and "was not found" in err and "DELETED" not in out
    assert fake.writes() == []


def test_read_back_http_error_other_than_404_is_failed(run):
    fake = FakeAsana(read_back=500)
    out, err, code = run(fake, [STORY])
    assert code == 1 and out.strip() == f"FAILED {STORY}"
    assert "HTTP 500" in err
