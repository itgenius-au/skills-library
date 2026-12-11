"""audit_triggers.py: one positive control per flag, and fail-closed page handling."""
import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(HERE), "audit_triggers.py")


def trig(tid, name, **kw):
    t = {"id": tid, "name": name, "enabled": True, "cron_expression": "", "ended_reason": "",
         "persist_session": False, "suspension_reason": ""}
    if "cron_expression" not in kw and "run_once_at" not in kw:
        t["run_once_at"] = "2026-12-01T00:00:00Z"
    t.update(kw)
    return t


def run(tmp_path, *pages, extra=(), raw=None):
    files = []
    for i, page in enumerate(pages):
        f = tmp_path / ("page%d.json" % i)
        f.write_text(raw[i] if raw else json.dumps(page))
        files.append(str(f))
    p = subprocess.run([sys.executable, SCRIPT, *extra, *files], capture_output=True, text=True)
    rows = {}
    lines = p.stdout.splitlines()
    if lines and lines[0].startswith("id\t"):
        head = lines[0].split("\t")
        for line in lines[1:]:
            if not line:
                break                                  # the table ends at the first blank line
            r = dict(zip(head, line.split("\t")))
            rows[r["id"]] = r
    return p.returncode, rows, p.stdout, p.stderr


def flags(rows, tid):
    return set(filter(None, rows[tid]["flags"].split(",")))


def test_each_flag_has_a_positive_control(tmp_path):
    ok = "ROUTINE_RUN_STATUS_SUCCEEDED"
    page1 = {"has_more": True, "next_cursor": "c1", "data": [
        trig("t_gone", "Follow up on refund", enabled=False, run_once_at="2026-01-02T00:00:00Z",
             ended_reason="auto_disabled_session_gone", persist_session=True, persistent_session_id="session_A"),
        trig("t_failed", "Check deploy", enabled=False, run_once_at="2026-01-02T00:00:00Z",
             ended_reason="run_once_fired", last_run={"status": "ROUTINE_RUN_STATUS_FAILED"}),
        trig("t_watch", "Watch inbox for reply", enabled=False, cron_expression="0 * * * *"),
        trig("t_susp", "Nightly thing", enabled=False, cron_expression="0 1 * * *", suspension_reason="quota"),
    ]}
    page2 = {"has_more": False, "cursor": "c1", "data": [
        trig("t_dup1", "Daily billing audit 2026-11-01", cron_expression="0 2 * * *", last_run={"status": ok}),
        trig("t_dup2", "daily billing audit (2026-11-02)", cron_expression="0 3 * * *", last_run={"status": ok},
             persist_session=True, persistent_session_id="session_B"),
        trig("t_pin", "Remind me", run_once_at="2026-12-02T00:00:00Z", persist_session=True,
             persistent_session_id="session_C"),
        trig("t_clean", "Fired fine", enabled=False, run_once_at="2026-01-02T00:00:00Z",
             ended_reason="run_once_fired", last_run={"status": ok}, persist_session=True,
             persistent_session_id="session_D"),
    ]}
    rc, rows, so, se = run(tmp_path, page1, page2)
    assert rc == 0, se
    assert len(rows) == 8
    assert "DROPPED" in flags(rows, "t_gone")
    assert "DROPPED" in flags(rows, "t_failed")
    assert "DISABLED-RECURRING" in flags(rows, "t_watch")
    assert "SUSPENDED" in flags(rows, "t_susp")
    assert "DUPLICATE" in flags(rows, "t_dup1") and "DUPLICATE" in flags(rows, "t_dup2")
    assert "NEW-SESSION-EACH-RUN" in flags(rows, "t_dup1")
    assert "NEW-SESSION-EACH-RUN" not in flags(rows, "t_dup2")
    assert flags(rows, "t_pin") == {"PINS-SESSION"}
    assert rows["t_pin"]["pinned_session"] == "session_C"
    assert "PINS-SESSION" in flags(rows, "t_dup2")
    assert flags(rows, "t_clean") == set()            # negative control: a clean row gets no flag
    assert rows["t_gone"]["link"] == "https://claude.ai/code/routines/t_gone"
    assert rows["t_gone"]["kind"] == "run-once" and rows["t_dup1"]["kind"] == "recurring"
    assert "DROPPED\t2" in so and "protected sessions" in so and "session_C" in so


def test_http_status_prefix_and_duplicate_rows_across_pages(tmp_path):
    page = {"has_more": False, "data": [trig("t1", "One")]}
    first = {"has_more": True, "next_cursor": "c", "data": [trig("t1", "One")]}
    last = dict(page, cursor="c")
    rc, rows, so, se = run(tmp_path, first, last, raw=["HTTP 200\n" + json.dumps(first), json.dumps(last)])
    assert rc == 0, se
    assert list(rows) == ["t1"]


def test_incomplete_page_set_is_a_read_error(tmp_path):
    page = {"has_more": True, "next_cursor": "c", "data": [trig("t1", "One")]}
    rc, rows, so, se = run(tmp_path, page)
    assert rc == 2 and "incomplete" in se
    rc, rows, so, se = run(tmp_path, {"data": [trig("t1", "One")]})
    assert rc == 2                                     # no has_more: cannot tell it is the last page
    rc, rows, so, se = run(tmp_path, page, extra=["--allow-partial"])
    assert rc == 1 and "PARTIAL" in so                 # a partial table never reads as a full pass
    # A page with a malformed has_more is a read error even when another page ends the set.
    last = {"has_more": False, "data": [trig("t2", "Two")]}
    rc, rows, so, se = run(tmp_path, {"has_more": "false", "data": [trig("t1", "One")]}, last)
    assert rc == 2


def test_garbage_is_a_read_error_and_no_files_is_usage(tmp_path):
    rc, _, _, se = run(tmp_path, {}, raw=["this is not json"])
    assert rc == 2
    rc, _, _, se = run(tmp_path, {"has_more": False, "data": "nope"})
    assert rc == 2
    p = subprocess.run([sys.executable, SCRIPT], capture_output=True, text=True)
    assert p.returncode == 2
    p = subprocess.run([sys.executable, SCRIPT, str(tmp_path / "absent.json")], capture_output=True, text=True)
    assert p.returncode == 2


def test_rows_it_cannot_read_are_unknown_and_exit_one(tmp_path):
    page = {"has_more": False, "data": [
        trig("t_ok", "Fine"),
        trig("t_noflag", "No enabled flag", enabled="yes"),
        trig("t_status", "Odd status", last_run={"status": "ROUTINE_RUN_STATUS_NEW_THING"}),
        {"name": "no id at all", "enabled": True},
        "not a dict",
    ]}
    rc, rows, so, se = run(tmp_path, page)
    assert rc == 1
    assert "UNKNOWN" in flags(rows, "t_noflag")
    assert "UNKNOWN" in flags(rows, "t_status")
    assert flags(rows, "t_ok") == set()
    assert so.count("UNKNOWN") >= 4                   # the two id-less rows are listed too


def test_names_are_made_safe_for_the_table(tmp_path):
    page = {"has_more": False, "data": [trig("t1", "Line one\nline\ttwo " + "x" * 200)]}
    rc, rows, so, se = run(tmp_path, page)
    assert rc == 0
    assert "\n" not in rows["t1"]["name"] and len(rows["t1"]["name"]) <= 80


def test_malformed_fields_never_give_a_clean_row(tmp_path):
    ok = {"status": "ROUTINE_RUN_STATUS_SUCCEEDED"}
    page = {"has_more": False, "data": [
        trig("t_control", "Clean control", last_run=ok),
        trig("t_persist", "String flag", cron_expression="0 1 * * *", persist_session="false"),
        trig("t_falsy", "Falsy status", last_run={"status": False}),
        trig("t_nostatus", "No status", last_run={}),
        trig("t_ended", "New end reason", enabled=False, ended_reason="auto_disabled_too_many_failures"),
        trig("t_nosched", "No schedule", cron_expression="", run_once_at=""),
        trig("t_cron", "Cron is a number", cron_expression=5),
        trig("t_lastrun", "Last run is text", last_run="FAILED"),
    ]}
    rc, rows, so, se = run(tmp_path, page)
    assert rc == 1
    assert flags(rows, "t_control") == set()
    for tid in ("t_persist", "t_falsy", "t_nostatus", "t_ended", "t_nosched", "t_cron", "t_lastrun"):
        assert flags(rows, tid) == {"UNKNOWN"}, tid


def test_same_id_with_different_content_is_unknown(tmp_path):
    first = {"has_more": True, "next_cursor": "c", "data": [trig("t1", "One"), trig("t2", "Two")]}
    second = {"has_more": False, "cursor": "c", "data": [
        trig("t1", "One", last_run={"status": "ROUTINE_RUN_STATUS_FAILED"}),   # differs: judge neither
        trig("t2", "Two"),                                                      # identical: one clean row
    ]}
    rc, rows, so, se = run(tmp_path, first, second)
    assert rc == 1
    assert flags(rows, "t1") == {"UNKNOWN"}
    assert flags(rows, "t2") == set()


# ---- page chain: every page on one unbroken chain from the first page to has_more false --------

def chain_pages():
    p1 = {"has_more": True, "next_cursor": "c1", "data": [trig("t1", "One")]}
    p2 = {"has_more": True, "cursor": "c1", "next_cursor": "c2", "data": [trig("t2", "Two")]}
    p3 = {"has_more": False, "cursor": "c2", "data": [trig("t3", "Three")]}
    return p1, p2, p3


def test_full_page_chain_is_complete_in_any_file_order(tmp_path):
    p1, p2, p3 = chain_pages()
    for order in ((p1, p2, p3), (p3, p1, p2)):
        rc, rows, so, se = run(tmp_path, *order)
        assert rc == 0, se
        assert sorted(rows) == ["t1", "t2", "t3"]


def test_missing_middle_page_is_incomplete(tmp_path):
    p1, _, p3 = chain_pages()
    rc, rows, so, se = run(tmp_path, p1, p3)
    assert rc == 2 and "gap" in se and "c1" in se
    assert not rows
    rc, rows, so, se = run(tmp_path, p1, p3, extra=["--allow-partial"])
    assert rc == 2                                     # a hole is not an unfetched tail


def test_single_complete_page_needs_no_cursor(tmp_path):
    rc, rows, so, se = run(tmp_path, {"has_more": False, "data": [trig("t1", "One")]})
    assert rc == 0, se


def test_pages_that_record_no_cursor_cannot_prove_completeness(tmp_path):
    p1, p2, p3 = chain_pages()
    p2.pop("cursor")
    p3.pop("cursor")
    rc, rows, so, se = run(tmp_path, p1, p2, p3)
    assert rc == 2 and "cursor" in se


def test_extra_page_or_repeated_cursor_is_incomplete(tmp_path):
    p1, p2, p3 = chain_pages()
    stray = {"has_more": False, "cursor": "zz", "data": [trig("t9", "Nine")]}
    rc, _, _, se = run(tmp_path, p1, p2, p3, stray)
    assert rc == 2 and "not on the chain" in se
    rc, _, _, se = run(tmp_path, p1, p2, dict(p3, cursor="c1"))
    assert rc == 2


def test_chain_that_ends_on_has_more_is_partial_only_with_the_flag(tmp_path):
    p1, p2, _ = chain_pages()
    rc, _, _, se = run(tmp_path, p1, p2)
    assert rc == 2 and "has_more: true" in se
    rc, rows, so, se = run(tmp_path, p1, p2, extra=["--allow-partial"])
    assert rc == 1 and "PARTIAL" in so


def test_single_page_fetched_with_a_cursor_is_incomplete(tmp_path):
    # It is not the first page, so the pages before it are missing.
    rc, rows, so, se = run(tmp_path, {"cursor": "c2", "has_more": False, "data": []})
    assert rc == 2 and "cursor" in se
    rc, rows, so, se = run(tmp_path, {"cursor": "c2", "has_more": False, "data": []}, extra=["--allow-partial"])
    assert rc == 2
