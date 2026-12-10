"""like_story.py: Like the newest comment by one author. No network; request is faked."""
import sys

import pytest

import like_story as ls

TASK = "1210000000000003"
URL = f"https://app.asana.com/0/0/{TASK}/f"
ME = "900"


def story(gid, created_at, author=ME, subtype="comment_added", liked=False):
    return {"gid": gid, "resource_subtype": subtype, "created_at": created_at,
            "created_by": {"gid": author}, "liked": liked}


class FakeAsana:
    """Serves the task's stories in pages of `page_size`; records every call.
    A PUT sets `liked` unless `put_sticks` is False; `read_back_fails` makes the
    read-back GET raise."""

    def __init__(self, stories, page_size=100, put_sticks=True, read_back_fails=False,
                 put_fails=False):
        self.put_fails = put_fails
        self.stories = stories
        self.page_size = page_size
        self.put_sticks = put_sticks
        self.read_back_fails = read_back_fails
        self.calls = []

    def __call__(self, method, path, token, data=None, params=None):
        self.calls.append((method, path, data, dict(params or {})))
        if path == f"/tasks/{TASK}/stories":
            assert method == "GET"
            start = int((params or {}).get("offset") or 0)
            page = self.stories[start:start + self.page_size]
            nxt = start + self.page_size
            more = {"offset": str(nxt)} if nxt < len(self.stories) else None
            return {"data": page, "next_page": more}
        gid = path.rsplit("/", 1)[1]
        row = next(s for s in self.stories if s["gid"] == gid)
        if method == "PUT":
            if self.put_fails == "lost":     # Asana applied it, the reply was lost
                row["liked"] = True
                raise TimeoutError("reply lost")
            if self.put_fails:
                raise RuntimeError("HTTP 403 PUT")
            assert data == {"data": {"liked": True}}
            if self.put_sticks:
                row["liked"] = True
            return {"data": row}
        if self.read_back_fails:
            raise RuntimeError("read-back boom")
        return {"data": row}

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]


@pytest.fixture
def run(monkeypatch, capsys):
    def _run(fake, argv):
        tokens = []
        monkeypatch.setattr(ls, "fetch_token", lambda **k: tokens.append(k) or "TOK")
        monkeypatch.setattr(ls, "request", fake)
        code = 0
        try:
            ls.main([TASK, *argv])
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
            if isinstance(exc.code, str):
                print(exc.code, file=sys.stderr)
        out = capsys.readouterr()
        return out.out, out.err, code, tokens
    return _run


def test_pages_to_the_second_page(run):
    # the newest comment by the author is past the first page of 2
    stories = [story("1", "2026-09-01T00:00:00Z"), story("2", "2026-09-02T00:00:00Z"),
               story("3", "2026-11-06T00:00:00Z")]
    fake = FakeAsana(stories, page_size=2)
    out, _, code, _ = run(fake, ["--author-gid", ME])
    assert code == 0 and out.strip() == "LIKED 3"
    story_reads = [c for c in fake.calls if c[1] == f"/tasks/{TASK}/stories"]
    assert len(story_reads) == 2 and story_reads[1][3]["offset"] == "2"


def test_picks_newest_comment_by_author_only(run):
    stories = [story("1", "2026-11-01T00:00:00Z"),
               story("2", "2026-11-05T00:00:00Z"),                       # newest by the author
               story("3", "2026-11-06T00:00:00Z", author="111"),         # newer, other author
               story("4", "2026-11-07T00:00:00Z", subtype="assigned"),   # newer, system story
               story("5", "2026-11-04T00:00:00Z")]
    fake = FakeAsana(stories)
    out, _, code, _ = run(fake, ["--author-gid", ME])
    assert code == 0 and out.strip() == "LIKED 2"
    assert [c[1] for c in fake.writes()] == ["/stories/2"]


def test_already_liked_writes_nothing(run):
    fake = FakeAsana([story("1", "2026-11-01T00:00:00Z", liked=True)])
    out, _, code, _ = run(fake, ["--author-gid", ME])
    assert code == 0 and out.strip() == "ALREADY_LIKED 1"
    assert fake.writes() == []


def test_no_matching_story_exits_nonzero_and_writes_nothing(run):
    fake = FakeAsana([story("1", "2026-11-01T00:00:00Z", author="111"),
                      story("2", "2026-11-02T00:00:00Z", subtype="assigned")])
    out, err, code, _ = run(fake, ["--author-gid", ME])
    assert code != 0 and "LIKED" not in out
    assert ME in err and "nothing liked" in err
    assert fake.writes() == []


def test_read_back_not_liked_prints_failed(run):
    fake = FakeAsana([story("1", "2026-11-01T00:00:00Z")], put_sticks=False)
    out, _, code, _ = run(fake, ["--author-gid", ME])
    assert code == 1 and out.strip() == "FAILED 1"


def test_read_back_error_prints_failed(run):
    fake = FakeAsana([story("1", "2026-11-01T00:00:00Z")], read_back_fails=True)
    out, err, code, _ = run(fake, ["--author-gid", ME])
    assert code == 1 and out.strip() == "FAILED 1"
    assert "read-back" in err


def test_put_error_prints_failed_not_a_traceback(run):
    fake = FakeAsana([story("1", "2026-11-01T00:00:00Z")], put_fails=True)
    out, err, code, _ = run(fake, ["--author-gid", ME])
    assert code == 1 and out.strip() == "FAILED 1"
    assert "HTTP 403" in err and "not liked" in err


def test_put_error_and_read_back_error_prints_failed(run):
    fake = FakeAsana([story("1", "2026-11-01T00:00:00Z")], put_fails=True,
                     read_back_fails=True)
    out, err, code, _ = run(fake, ["--author-gid", ME])
    assert code == 1 and out.strip() == "FAILED 1"
    assert "request failed and the read-back failed" in err


def test_lost_put_reply_that_landed_reads_back_as_liked(run):
    fake = FakeAsana([story("1", "2026-11-01T00:00:00Z")], put_fails="lost")
    out, err, code, _ = run(fake, ["--author-gid", ME])
    assert code == 0 and out.strip() == "LIKED 1"
    assert "reply lost" in err


def test_bad_task_argument_is_a_clean_refusal(monkeypatch):
    with pytest.raises(SystemExit) as exc:
        ls.main(["not-a-task", "--author-gid", ME])
    assert "refusing to like" in str(exc.value)


def test_dry_run_prints_choice_and_writes_nothing(run):
    fake = FakeAsana([story("1", "2026-11-01T00:00:00Z"), story("2", "2026-11-05T01:02:03Z")])
    out, _, code, _ = run(fake, ["--author-gid", ME, "--dry-run"])
    assert code == 0 and "story 2" in out and "2026-11-05T01:02:03Z" in out
    assert "LIKED" not in out
    assert fake.writes() == []


def test_personal_flag_picks_the_personal_token(run):
    fake = FakeAsana([story("1", "2026-11-01T00:00:00Z")])
    _, _, code, tokens = run(fake, ["--author-gid", ME, "--personal"])
    assert code == 0 and tokens == [{"personal": True}]
    fake2 = FakeAsana([story("1", "2026-11-01T00:00:00Z")])
    _, _, _, tokens2 = run(fake2, ["--author-gid", ME])
    assert tokens2 == [{"personal": False}]


def test_task_url_is_accepted(monkeypatch, capsys):
    fake = FakeAsana([story("1", "2026-11-01T00:00:00Z")])
    monkeypatch.setattr(ls, "fetch_token", lambda **k: "TOK")
    monkeypatch.setattr(ls, "request", fake)
    ls.main([URL, "--author-gid", ME])
    assert capsys.readouterr().out.strip() == "LIKED 1"


def test_author_gid_must_be_numeric():
    with pytest.raises(SystemExit):
        ls.main([TASK, "--author-gid", "not-a-gid"])
