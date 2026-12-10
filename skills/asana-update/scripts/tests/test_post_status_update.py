"""Project status update writer; the HTTP layer is faked, no real Asana calls."""
from datetime import datetime, timedelta, timezone

import pytest

import _asana
import post_status_update as psu

PROJECT = "1200000000000001"
ME = "1111111111111111"
ARGS = [PROJECT, "--title", "Week 48", "--status", "on_track", "--text", "All good this week."]


def _ago(hours):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _plain_text(posted):
    """What Asana's plain `text` field holds: the text as sent, or the HTML with tags gone and entities decoded."""
    import html as _html
    import re as _re
    if posted.get("text") is not None:
        return posted["text"]
    return _html.unescape(_re.sub(r"<[^>]+>", " ", posted.get("html_text") or ""))


class FakeAsana:
    def __init__(self, rows=None, list_fails=False, readback=None, readback_fails=False,
                 post_error=None, post_lands=True, me=None, list_fails_after_post=False):
        self.rows = list(rows or [])
        self.list_fails = list_fails
        self.list_fails_after_post = list_fails_after_post
        self.readback = readback or {}
        self.readback_fails = readback_fails
        self.post_error = post_error
        self.post_lands = post_lands
        self.me = me
        self.calls = []
        self.posted = None

    def __call__(self, method, path, token, data=None, params=None):
        assert token == "fake-token"
        self.calls.append((method, path, data, params))
        if path == "/users/me":
            return {"data": self.me or {"gid": ME, "name": "Jon Harvey", "email": "jon@example.com"}}
        if method == "GET" and path == "/status_updates":
            assert params["parent"] == PROJECT
            if (self.list_fails and self.posted is None) or (self.list_fails_after_post and self.posted):
                raise RuntimeError("list boom")
            return {"data": list(self.rows)}
        if method == "POST" and path == "/status_updates":
            self.posted = data["data"]
            if self.post_lands:
                self.rows.append({"gid": "SU9", "title": self.posted["title"],
                                  "status_type": self.posted["status_type"],
                                  "text": _plain_text(self.posted),
                                  "created_at": _ago(0)})
            if self.post_error:
                raise self.post_error
            return {"data": {"gid": "SU9"}}
        if method == "GET" and path.startswith("/status_updates/"):
            if self.readback_fails:
                raise RuntimeError("readback boom")
            row = {"gid": "SU9", "title": self.posted["title"], "status_type": self.posted["status_type"],
                   "text": _plain_text(self.posted)}
            row.update(self.readback)
            return {"data": row}
        raise AssertionError(f"unexpected request: {method} {path}")

    def writes(self):
        return [c for c in self.calls if c[0] in ("POST", "PUT", "DELETE")]


@pytest.fixture
def setup(monkeypatch):
    def install(fake, agent=True):
        monkeypatch.setattr(_asana, "fetch_token", lambda **kw: "fake-token")
        monkeypatch.setattr(_asana, "request", fake)
        monkeypatch.setattr(_asana, "AGENT_USER_GIDS", [ME] if agent else [])
    return install


def test_dry_run_prints_the_post_and_makes_no_write(setup, capsys):
    fake = FakeAsana()
    setup(fake)
    assert psu.main([*ARGS, "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "Title: Week 48" in out and "Status: on_track" in out and "All good this week." in out
    assert fake.writes() == []


def test_missing_status_is_a_usage_error(setup, capsys):
    setup(FakeAsana())
    with pytest.raises(SystemExit) as exc:
        psu.main([PROJECT, "--title", "T", "--text", "body"])
    assert exc.value.code == 2
    assert "--status" in capsys.readouterr().err


def test_unknown_status_is_refused(setup):
    setup(FakeAsana())
    with pytest.raises(SystemExit) as exc:
        psu.main([PROJECT, "--title", "T", "--status", "green", "--text", "body"])
    assert exc.value.code == 2


def test_happy_path_posts_once_and_reads_back(setup, capsys):
    fake = FakeAsana()
    setup(fake)
    assert psu.main(ARGS) == 0
    assert capsys.readouterr().out.startswith("Posted status update SU9 ")
    assert len(fake.writes()) == 1
    assert fake.posted == {"parent": PROJECT, "status_type": "on_track", "title": "Week 48",
                           "text": "All good this week."}
    assert ("GET", "/status_updates/SU9") in [(c[0], c[1]) for c in fake.calls]


def test_text_file_is_read_as_utf8(setup, tmp_path):
    body = tmp_path / "body.txt"
    body.write_text("Café open ✅\n", encoding="utf-8")
    fake = FakeAsana()
    setup(fake)
    assert psu.main([PROJECT, "--title", "T", "--status", "at_risk", "--text-file", str(body)]) == 0
    assert fake.posted["text"] == "Café open ✅"


def test_readback_mismatch_is_failed(setup, capsys):
    fake = FakeAsana(readback={"status_type": "off_track"})
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        psu.main(ARGS)
    assert str(exc.value).startswith("FAILED") and "off_track" in str(exc.value)
    assert len(fake.writes()) == 1
    assert "Posted status update" not in capsys.readouterr().out


def test_readback_missing_text_is_failed(setup):
    fake = FakeAsana(readback={"text": "something else"})
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        psu.main(ARGS)
    assert str(exc.value).startswith("FAILED") and "text" in str(exc.value)


def test_readback_that_cannot_run_is_uncertain(setup):
    fake = FakeAsana(readback_fails=True)
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        psu.main(ARGS)
    assert str(exc.value).startswith("UNCERTAIN") and "SU9" in str(exc.value)
    assert len(fake.writes()) == 1


def test_failed_duplicate_check_read_stops_before_any_post(setup):
    fake = FakeAsana(list_fails=True)
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        psu.main(ARGS)
    assert "nothing posted" in str(exc.value)
    assert fake.writes() == []


def test_identical_recent_update_is_refused(setup):
    fake = FakeAsana(rows=[{"gid": "OLD", "title": "Week 48", "text": "All good this week.",
                            "status_type": "on_track", "created_at": _ago(2)}])
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        psu.main(ARGS)
    assert "OLD" in str(exc.value) and "--allow-duplicate" in str(exc.value)
    assert fake.writes() == []


def test_allow_duplicate_posts(setup):
    fake = FakeAsana(rows=[{"gid": "OLD", "title": "Week 48", "text": "All good this week.",
                            "status_type": "on_track", "created_at": _ago(2)}])
    setup(fake)
    assert psu.main([*ARGS, "--allow-duplicate"]) == 0
    assert len(fake.writes()) == 1


def test_old_or_different_updates_are_not_duplicates(setup):
    rows = [{"gid": "A", "title": "Week 48", "text": "All good this week.", "created_at": _ago(30)},
            {"gid": "B", "title": "Week 48", "text": "Different text.", "created_at": _ago(1)},
            {"gid": "C", "title": "Other", "text": "All good this week.", "created_at": _ago(1)}]
    fake = FakeAsana(rows=rows)
    setup(fake)
    assert psu.main(ARGS) == 0
    assert len(fake.writes()) == 1


def test_lost_response_but_landed_is_reported_as_posted(setup, capsys):
    fake = FakeAsana(post_error=TimeoutError("timed out"), post_lands=True)
    setup(fake)
    assert psu.main(ARGS) == 0
    captured = capsys.readouterr()
    assert captured.out.startswith("Posted status update SU9 ")
    assert "lost" in captured.err
    assert len(fake.writes()) == 1  # never a second POST


def test_failed_post_that_did_not_land_is_failed(setup):
    fake = FakeAsana(post_error=TimeoutError("timed out"), post_lands=False)
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        psu.main(ARGS)
    assert str(exc.value).startswith("FAILED") and "timed out" in str(exc.value)
    assert len(fake.writes()) == 1


def test_lost_response_and_unreadable_list_is_uncertain(setup):
    fake = FakeAsana(post_error=TimeoutError("timed out"), list_fails_after_post=True)
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        psu.main(ARGS)
    assert str(exc.value).startswith("UNCERTAIN")
    assert len(fake.writes()) == 1


def test_personal_token_gets_the_author_line_like_a_comment(setup, monkeypatch):
    monkeypatch.setattr(_asana, "MY_USER_GID", ME)
    fake = FakeAsana()
    setup(fake, agent=False)
    assert psu.main(ARGS) == 0
    assert fake.posted["text"] == "Written by Claude for Jon.\nAll good this week."


def test_service_account_gets_no_author_line(setup, monkeypatch):
    monkeypatch.setattr(_asana, "MY_USER_GID", ME)
    fake = FakeAsana(me={"gid": "2222222222222222", "name": "Alexbot (Alex's Agent)"})
    setup(fake, agent=False)
    monkeypatch.setattr(_asana, "AGENT_USER_GIDS", ["2222222222222222"])
    assert psu.main(ARGS) == 0
    assert fake.posted["text"] == "All good this week."


def test_author_line_is_shown_in_the_dry_run_and_not_counted_as_text(setup, monkeypatch, capsys):
    monkeypatch.setattr(_asana, "MY_USER_GID", ME)
    fake = FakeAsana(rows=[{"gid": "OLD", "title": "Week 48",
                            "text": "Written by Claude for Jon.\nAll good this week.", "created_at": _ago(1)}])
    setup(fake, agent=False)
    psu.main([*ARGS, "--dry-run"])
    assert "Author line: added" in capsys.readouterr().out
    with pytest.raises(SystemExit):  # the earlier post carried the line; it is still the same text
        psu.main(ARGS)


def test_html_with_hr_is_refused(tmp_path, setup):
    page = tmp_path / "b.html"
    page.write_text("<strong>Summary</strong>\n<hr>\nDetail", encoding="utf-8")
    fake = FakeAsana()
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        psu.main([PROJECT, "--title", "T", "--status", "on_track", "--html-file", str(page)])
    assert "<hr>" in str(exc.value)
    assert fake.calls == []


def test_html_body_posts_as_html_text(tmp_path, setup):
    page = tmp_path / "b.html"
    page.write_text("<strong>Done</strong>\n<ul><li>one</li><li>two</li></ul>", encoding="utf-8")
    fake = FakeAsana()
    setup(fake)
    assert psu.main([PROJECT, "--title", "T", "--status", "complete", "--html-file", str(page)]) == 0
    assert fake.posted["html_text"].startswith("<body>") and "text" not in fake.posted


def test_empty_body_is_refused(setup):
    fake = FakeAsana()
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        psu.main([PROJECT, "--title", "T", "--status", "on_track", "--text", "   "])
    assert "empty" in str(exc.value)
    assert fake.calls == []


def test_draft_first_config_blocks_a_live_post_without_approved(setup, monkeypatch):
    import _defaults
    d, problem = _defaults.parse({"post_mode": "draft-first"})
    monkeypatch.setattr(_asana, "WRITE_DEFAULTS", d)
    monkeypatch.setattr(_asana, "WRITE_DEFAULTS_PROBLEM", problem)
    fake = FakeAsana()
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        psu.main(ARGS)
    assert "draft-first" in str(exc.value)
    assert fake.writes() == []
    assert psu.main([*ARGS, "--approved"]) == 0


def test_plain_text_with_a_less_than_sign_is_not_a_failed_readback(setup, capsys):
    fake = FakeAsana(readback={"html_text": "<body>Latency &lt; 100 ms</body>"})
    setup(fake)
    args = ["Latency < 100 ms" if a == "All good this week." else a for a in ARGS]
    assert psu.main(args) == 0
    assert capsys.readouterr().out.startswith("Posted status update SU9 ")


def test_a_changed_sign_or_decimal_point_is_a_different_body():
    assert psu._key("Net change: -$1,000") != psu._key("Net change: $1,000")
    assert psu._key("Growth 1.5%") != psu._key("Growth 15%")


def test_custom_author_label_is_stripped_in_key_and_readback(setup, monkeypatch, capsys):
    monkeypatch.setattr(_asana, "AUTHOR_LABEL", "MyAgent")
    monkeypatch.setattr(_asana, "MY_USER_GID", ME)
    fake = FakeAsana(rows=[{"gid": "OLD", "title": "Week 48",
                            "text": "Written by MyAgent for Jon.\nAll good this week.", "created_at": _ago(1)}])
    setup(fake, agent=False)
    with pytest.raises(SystemExit) as exc:
        psu.main(ARGS)
    assert "duplicate" in str(exc.value).lower() or "already posted" in str(exc.value).lower()
    fake2 = FakeAsana(readback={"text": "Written by MyAgent for Jon.\nAll good this week.",
                                "html_text": "<body>Written by MyAgent for Jon.<br>All good this week.</body>"})
    setup(fake2, agent=False)
    assert psu.main(ARGS) == 0
    assert capsys.readouterr().out.startswith("Posted status update SU9 ")
    assert psu._key("<body>All  good\nthis week.</body>", is_html=True) == psu._key("all good this week.")
    # plain text keeps its angle brackets; an HTML body's entities decode to the same characters
    assert psu._key("Latency < 100 ms; throughput > 50") != psu._key("Latency < 200 ms; throughput > 50")
    assert psu._key("<body>Latency &lt; 100 ms; throughput &gt; 50</body>", is_html=True) \
        == psu._key("Latency < 100 ms; throughput > 50")


def test_plain_text_readback_with_extra_characters_is_failed(setup):
    fake = FakeAsana(readback={"text": "All good this week. Not."})
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        psu.main(ARGS)
    assert "FAILED" in str(exc.value) and "differs" in str(exc.value)
