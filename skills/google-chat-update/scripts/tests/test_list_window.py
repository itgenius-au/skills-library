#!/usr/bin/env python3
"""Tests for chat-post.py `list --since/--until` (read a time window, oldest first, paged).

Driven through the argument parser (main) into the real cmd_list; read_token and _http are
stubbed, so no network."""
import importlib.util
import pathlib
import urllib.parse

import pytest

MOD_PATH = pathlib.Path(__file__).resolve().parents[1] / "chat-post.py"
_spec = importlib.util.spec_from_file_location("chat_post", MOD_PATH)
chat_post = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chat_post)


def _msg(n):
    return {"name": f"spaces/S/messages/T.{n}", "createTime": f"2026-11-01T00:00:{n % 60:02d}Z",
            "text": f"m{n}", "sender": {"name": "users/1"}, "thread": {"name": "spaces/S/threads/T"}}


def _run(monkeypatch, capsys, argv, pages):
    """Run `chat-post.py list spaces/S <argv>`; `pages` are the responses in order.
    Returns (stdout, list of parsed query dicts, one per call)."""
    queries = []
    it = iter(pages)
    monkeypatch.setattr(chat_post, "read_token", lambda *a: "TOK")

    def fake_http(method, url, token, *a, **k):
        queries.append(urllib.parse.parse_qs(urllib.parse.urlparse(url).query))
        return next(it)
    monkeypatch.setattr(chat_post, "_http", fake_http)
    monkeypatch.setattr(chat_post.sys, "argv", ["chat-post.py", "list", "spaces/S"] + argv)
    chat_post.main()
    return capsys.readouterr().out, queries


def _names(out):
    return [line.split(" | ")[1] for line in out.splitlines() if " | name=" in line]


def test_no_window_is_one_page_newest_first_size_30(monkeypatch, capsys):
    out, q = _run(monkeypatch, capsys, [], [{"messages": [_msg(1)], "nextPageToken": "NEXT"}])
    assert len(q) == 1                                  # one page only, even with a nextPageToken
    assert q[0]["pageSize"] == ["30"]
    assert q[0]["orderBy"] == ["createTime desc"]
    assert "filter" not in q[0]


def test_no_window_explicit_limit_is_the_page_size(monkeypatch, capsys):
    _, q = _run(monkeypatch, capsys, ["--limit", "7"], [{"messages": []}])
    assert q[0]["pageSize"] == ["7"]
    assert q[0]["orderBy"] == ["createTime desc"]


def test_window_without_limit_returns_over_30_across_pages_oldest_first(monkeypatch, capsys):
    p1 = {"messages": [_msg(i) for i in range(20)], "nextPageToken": "P2"}
    p2 = {"messages": [_msg(i) for i in range(20, 40)]}
    out, q = _run(monkeypatch, capsys, ["--since", "2026-11-01"], [p1, p2])
    assert _names(out) == [f"name=spaces/S/messages/T.{i}" for i in range(40)]   # in order, none repeated
    assert len(q) == 2
    assert q[0]["orderBy"] == ["createTime ASC"]
    assert q[0]["pageSize"] == ["1000"]
    assert "pageToken" not in q[0] and q[1]["pageToken"] == ["P2"]
    assert "None" not in {v for d in q for vals in d.values() for v in vals}


def test_window_limit_stops_early_and_sets_page_size(monkeypatch, capsys):
    p1 = {"messages": [_msg(i) for i in range(10)], "nextPageToken": "P2"}
    out, q = _run(monkeypatch, capsys, ["--since", "2026-11-01", "--limit", "4"], [p1])
    assert len(_names(out)) == 4
    assert len(q) == 1                                  # stopped at the limit: no second call
    assert q[0]["pageSize"] == ["4"]


def test_window_limit_spans_pages_and_stops_on_the_exact_count(monkeypatch, capsys):
    p1 = {"messages": [_msg(i) for i in range(3)], "nextPageToken": "P2"}
    p2 = {"messages": [_msg(i) for i in range(3, 5)], "nextPageToken": "P3"}
    out, q = _run(monkeypatch, capsys, ["--since", "2026-11-01", "--limit", "5"], [p1, p2])
    assert len(_names(out)) == 5
    assert len(q) == 2                                  # the limit landed on the last message of page 2


def test_window_limit_zero_exits_2(monkeypatch, capsys):
    with pytest.raises(SystemExit) as e:
        _run(monkeypatch, capsys, ["--since", "2026-11-01", "--limit", "0"], [])
    assert e.value.code == 2
    assert "--limit must be 1 or more" in capsys.readouterr().err


def test_window_limit_over_1000_caps_page_size(monkeypatch, capsys):
    _, q = _run(monkeypatch, capsys, ["--since", "2026-11-01", "--limit", "5000"], [{"messages": []}])
    assert q[0]["pageSize"] == ["1000"]


def test_page_cap_prints_warning(monkeypatch, capsys):
    pages = [{"messages": [_msg(1)], "nextPageToken": "MORE"}] * chat_post.LIST_WINDOW_MAX_PAGES
    out, q = _run(monkeypatch, capsys, ["--since", "2026-11-01"], pages)
    assert len(q) == chat_post.LIST_WINDOW_MAX_PAGES == 50
    assert len(_names(out)) == 50                       # every page was printed before the warning
    assert "WARNING: stopped at 50 pages; newer messages in the window were NOT listed." in out


def test_no_warning_when_window_ends_before_the_cap(monkeypatch, capsys):
    out, _ = _run(monkeypatch, capsys, ["--since", "2026-11-01"], [{"messages": [_msg(1)]}])
    assert "WARNING" not in out


def test_since_and_until_are_one_filter_string_joined_by_AND(monkeypatch, capsys):
    _, q = _run(monkeypatch, capsys, ["--since", "2026-11-01", "--until", "2026-11-03"],
                [{"messages": []}])
    assert q[0]["filter"] == ['createTime > "2026-11-01T00:00:00Z" AND createTime < "2026-11-04T00:00:00Z"']


def test_until_alone(monkeypatch, capsys):
    _, q = _run(monkeypatch, capsys, ["--until", "2026-11-03"], [{"messages": []}])
    assert q[0]["filter"] == ['createTime < "2026-11-04T00:00:00Z"']
    assert q[0]["orderBy"] == ["createTime ASC"]


def test_same_day_window_reads_the_whole_day(monkeypatch, capsys):
    _, q = _run(monkeypatch, capsys, ["--since", "2026-11-17", "--until", "2026-11-17"],
                [{"messages": []}])
    assert q[0]["filter"] == ['createTime > "2026-11-17T00:00:00Z" AND createTime < "2026-11-18T00:00:00Z"']


def test_until_date_rolls_over_month_end(monkeypatch, capsys):
    _, q = _run(monkeypatch, capsys, ["--until", "2026-12-31"], [{"messages": []}])
    assert q[0]["filter"] == ['createTime < "2027-01-01T00:00:00Z"']


def test_datetime_input_is_used_as_given_in_utc(monkeypatch, capsys):
    _, q = _run(monkeypatch, capsys,
                ["--since", "2026-11-17T09:30:00+10:00", "--until", "2026-11-17T12:00:00Z"],
                [{"messages": []}])
    assert q[0]["filter"] == ['createTime > "2026-11-16T23:30:00Z" AND createTime < "2026-11-17T12:00:00Z"']


@pytest.mark.parametrize("flag,value", [
    ("--since", "17/11/2026"), ("--since", "not-a-date"), ("--until", "2026-13-01"),
    ("--until", "2026-11-17T25:00:00Z"),
])
def test_bad_date_exits_2(monkeypatch, capsys, flag, value):
    with pytest.raises(SystemExit) as e:
        _run(monkeypatch, capsys, [flag, value], [])
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert flag in err and "YYYY-MM-DD" in err      # our message, not argparse's "unrecognized"


@pytest.mark.parametrize("since,until", [
    ("2026-11-19", "2026-11-17"),                       # reversed by more than a day
    ("2026-11-18", "2026-11-17"),                       # the bare until date rolls to the same instant
    ("2026-11-17T12:00:00Z", "2026-11-17T12:00:00Z"),   # empty window
    ("2026-11-17T12:00:00Z", "2026-11-17T11:59:59Z"),   # reversed datetimes
])
def test_since_not_before_until_exits_2(monkeypatch, capsys, since, until):
    with pytest.raises(SystemExit) as e:
        _run(monkeypatch, capsys, ["--since", since, "--until", until], [])
    assert e.value.code == 2
    assert "--since must be before --until" in capsys.readouterr().err


def test_fractional_seconds_are_kept_in_the_filter(monkeypatch, capsys):
    _, q = _run(monkeypatch, capsys,
                ["--since", "2026-11-17T12:00:00.100Z", "--until", "2026-11-17T12:00:00.900Z"],
                [{"messages": []}])
    assert q[0]["filter"] == ['createTime > "2026-11-17T12:00:00.100Z" AND createTime < "2026-11-17T12:00:00.900Z"']


def test_nine_digit_fraction_is_sent_as_given(monkeypatch, capsys):
    _, q = _run(monkeypatch, capsys,
                ["--since", "2026-11-17T12:00:00.123456789Z", "--until", "2026-11-17T12:00:01.987654321Z"],
                [{"messages": []}])
    assert q[0]["filter"] == ['createTime > "2026-11-17T12:00:00.123456789Z" AND createTime < "2026-11-17T12:00:01.987654321Z"']


def test_nine_digit_fraction_with_offset_keeps_digits_in_utc(monkeypatch, capsys):
    _, q = _run(monkeypatch, capsys, ["--since", "2026-11-17T09:30:00.123456789+10:00"], [{"messages": []}])
    assert q[0]["filter"] == ['createTime > "2026-11-16T23:30:00.123456789Z"']


def test_window_full_flag_still_prints_whole_text(monkeypatch, capsys):
    m = _msg(1)
    m["text"] = "x" * 300
    out, _ = _run(monkeypatch, capsys, ["--since", "2026-11-01", "--full"], [{"messages": [m]}])
    assert "x" * 300 in out
