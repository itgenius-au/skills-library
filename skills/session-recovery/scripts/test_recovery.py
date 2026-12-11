import json
import os
import subprocess
import sys
import time

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import recovery as R  # noqa: E402



@pytest.fixture(autouse=True)
def iso(tmp_path, monkeypatch):
    """Point every config and state path at tmp, so no test touches the real ~/.claude."""
    cfgdir = tmp_path / "dotclaude"
    cfgdir.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(cfgdir))
    monkeypatch.delenv("SESSION_RECOVERY_CONFIG", raising=False)
    monkeypatch.delenv("SESSION_PIN_CAP", raising=False)
    # A healthy host and no link wait by default: the real /proc and a real poll would make every resume test
    # depend on this machine's load and take seconds.
    _meminfo(tmp_path, monkeypatch, 16 * 1024 * 1024)
    monkeypatch.setattr(os, "getloadavg", lambda: (0.0, 0.0, 0.0))
    monkeypatch.setattr(os, "cpu_count", lambda: 4)
    monkeypatch.setattr(R, "LINK_WAIT_S", 0)
    return cfgdir


def _meminfo(tmp_path, monkeypatch, kib):
    """Point the load gate at a fake /proc/meminfo; kib=None writes a file with no MemAvailable line."""
    f = tmp_path / "meminfo"
    f.write_text("MemTotal: 1 kB\n" if kib is None else f"MemTotal: 99999999 kB\nMemAvailable: {kib} kB\n")
    monkeypatch.setattr(R, "MEMINFO", str(f))


SESS = {"id": "session_ABC", "title": "T", "session_status": "SESSION_STATUS_RUNNING",
        "connection_status": "disconnected", "updated_at": "2026-10-13T12:00:00Z",
        "created_at": "2026-10-12T00:00:00Z", "origin": "web"}


def test_load_both_page_forms(tmp_path):
    page = {"data": [SESS], "has_more": False}
    bare = tmp_path / "bare.json"
    bare.write_text(json.dumps(page))
    raw = tmp_path / "raw.txt"
    raw.write_text('<other-session id="x">\n' + json.dumps({"ccr": page}) + "\n</other-session>")
    assert R.load_page(str(bare)) == [SESS]
    assert R.load_page(str(raw)) == [SESS]
    assert len(R.load_pages([str(bare), str(raw)])) == 1  # dedup by id


def test_load_page_accepts_a_saved_get_session_result(tmp_path):
    raw = tmp_path / "get.txt"
    raw.write_text('<other-session nonce="n">\n' + json.dumps({"ccr": SESS}) + "\n</other-session nonce=\"n\">")
    bare = tmp_path / "get.json"
    bare.write_text(json.dumps({"ccr": SESS}))
    assert R.load_page(str(raw)) == [SESS]
    assert R.load_page(str(bare)) == [SESS]


def test_later_file_fills_a_field_the_list_row_lacked(tmp_path):
    listed = {k: v for k, v in SESS.items() if k != "connection_status"}
    page = tmp_path / "page.json"
    page.write_text(json.dumps({"data": [listed, dict(listed, id="session_OTHER")]}))
    got = tmp_path / "get.json"
    got.write_text(json.dumps({"ccr": dict(SESS, title="T2")}))
    merged = R.load_pages([str(page), str(got)])
    assert [s["id"] for s in merged] == ["session_ABC", "session_OTHER"]
    assert merged[0]["connection_status"] == "disconnected"
    assert merged[0]["title"] == "T"  # a later file fills gaps only; it never replaces a present value
    assert "connection_status" not in merged[1]


def test_a_later_stale_file_does_not_replace_a_present_value(tmp_path):
    fresh = tmp_path / "fresh.json"
    fresh.write_text(json.dumps({"data": [SESS]}))
    stale = tmp_path / "stale.json"
    stale.write_text(json.dumps({"ccr": dict(SESS, connection_status="connected",
                                             session_status="SESSION_STATUS_ARCHIVED")}))
    merged = R.load_pages([str(fresh), str(stale)])
    assert merged[0]["connection_status"] == "disconnected"
    assert merged[0]["session_status"] == "SESSION_STATUS_RUNNING"


@pytest.mark.parametrize("missing", ["absent", "", None])
def test_inventory_row_without_connection_status_is_unknown_not_clean(tmp_path, capsys, missing):
    """Positive control: a live row with no connection_status must not read as 'disconnected: 0'."""
    listed = {k: v for k, v in SESS.items() if k != "connection_status"}
    if missing != "absent":
        listed["connection_status"] = missing
    listed["title"] = None
    archived = dict(listed, id="session_OLD", session_status="SESSION_STATUS_ARCHIVED")
    page = tmp_path / "page.json"
    page.write_text(json.dumps({"data": [listed, archived]}))
    work = str(tmp_path / "w")
    assert R.main(["--work", work, "inventory", "--sessions", str(page)]) == 3
    out = capsys.readouterr().out
    assert "UNKNOWN" in out and "session_ABC" in out and "session_OLD" not in out
    assert "disconnected: 0 | unknown: 1" in out
    assert json.load(open(os.path.join(work, "inventory.json"))) == []


def test_inventory_get_session_file_resolves_the_unknown_row(tmp_path, capsys):
    listed = {k: v for k, v in SESS.items() if k != "connection_status"}
    page = tmp_path / "page.json"
    page.write_text(json.dumps({"data": [listed]}))
    got = tmp_path / "get.txt"
    got.write_text(json.dumps({"ccr": SESS}))
    work = str(tmp_path / "w")
    assert R.main(["--work", work, "inventory", "--sessions", str(page), str(got)]) == 0
    out = capsys.readouterr().out
    assert "UNKNOWN" not in out and "disconnected: 1 | unknown: 0" in out
    assert [r["remote"] for r in json.load(open(os.path.join(work, "inventory.json")))] == ["session_ABC"]


# ---------- inventory: a row with no connection_status and a VM job needs no lookup ----------

def _no_field(sid, **kw):
    return dict({k: v for k, v in SESS.items() if k != "connection_status"}, id=sid, **kw)


def _job_for(iso, sid, uuid, short):
    d = iso / "jobs" / short
    d.mkdir(parents=True, exist_ok=True)
    state = {"bridgeSessionId": "cse_" + sid.split("_", 1)[1], "daemonShort": short, "state": "done"}
    if uuid:
        state["sessionId"] = uuid
    (d / "state.json").write_text(json.dumps(state))


def test_offline_basis():
    job = {"sessionId": "u1"}
    live, dead = (lambda u: 4242), (lambda u: None)
    assert R.offline_basis({"connection_status": "disconnected"}, job, live) == "reported"
    assert R.offline_basis({"connection_status": "connected"}, job, dead) is None
    assert R.offline_basis({}, job, dead) == "no live worker"
    assert R.offline_basis({}, job, live) is None
    assert R.offline_basis({}, None, dead) is None           # no job
    assert R.offline_basis({}, {"daemonShort": "x"}, dead) is None  # a job with no id
    assert R.offline_basis({}, job, None) is None            # this machine cannot say


def test_inventory_decides_job_rows_locally_and_lists_only_the_rest(iso, tmp_path, capsys):
    # When list_sessions rows lack the session_id field, each row needs a get_session lookup.
    _job_for(iso, "session_DEAD", "u-dead", "deadbeef")
    _job_for(iso, "session_LIVE", "u-live", "cafebabe")
    _job_for(iso, "session_NOID", None, "0badc0de")
    _record(iso, str(os.getpid()), {"sessionId": "u-live", "pid": os.getpid()})
    page = tmp_path / "page.json"
    page.write_text(json.dumps({"data": [
        _no_field("session_DEAD", title=None), _no_field("session_LIVE"), _no_field("session_NOID", title="No id"),
        _no_field("session_HOST", title="Host one"),
        _no_field("session_OLD", session_status="SESSION_STATUS_ARCHIVED")]}))
    work = str(tmp_path / "w")
    assert R.main(["--work", work, "inventory", "--sessions", str(page)]) == 3
    inv = json.load(open(os.path.join(work, "inventory.json")))
    assert [(r["short"], r["offline_basis"], r["title"]) for r in inv] == [("deadbeef", "no live worker", "")]
    out = capsys.readouterr().out
    assert "disconnected: 1 | unknown: 2" in out and "from the local worker check" in out
    assert "left out as running on this machine (no connection_status, VM job has a live worker): 1" in out
    assert "UNKNOWN  session_HOST | Host one" in out and "UNKNOWN  session_NOID | No id" in out
    assert "session_LIVE" not in out and "session_OLD" not in out


def test_inventory_exits_clean_when_every_row_is_decided(iso, tmp_path, capsys):
    _job_for(iso, "session_DEAD", "u-dead", "deadbeef")
    page = tmp_path / "page.json"
    page.write_text(json.dumps({"data": [_no_field("session_DEAD")]}))
    assert R.main(["--work", str(tmp_path / "w"), "inventory", "--sessions", str(page)]) == 0
    assert "UNKNOWN" not in capsys.readouterr().out


def test_an_unreadable_record_leaves_every_no_field_row_unknown(iso, tmp_path, capsys):
    # Codex finding: an unreadable record must not read as "no live worker".
    _job_for(iso, "session_DEAD", "u-dead", "deadbeef")
    path = _record(iso, str(os.getpid()), "{half")
    page = tmp_path / "page.json"
    page.write_text(json.dumps({"data": [_no_field("session_DEAD")]}))
    work = str(tmp_path / "w")
    assert R.main(["--work", work, "inventory", "--sessions", str(page)]) == 3
    assert json.load(open(os.path.join(work, "inventory.json"))) == []
    out = capsys.readouterr().out
    assert f"WARNING 1 session record(s) cannot be read, first {path}" in out and "UNKNOWN  session_DEAD" in out


def test_a_reported_status_still_wins_over_the_local_check(iso, tmp_path):
    _job_for(iso, "session_ABC", "u1", "deadbeef")
    _record(iso, str(os.getpid()), {"sessionId": "u1", "pid": os.getpid()})
    page = tmp_path / "page.json"
    page.write_text(json.dumps({"data": [SESS]}))
    work = str(tmp_path / "w")
    assert R.main(["--work", work, "inventory", "--sessions", str(page)]) == 0
    assert json.load(open(os.path.join(work, "inventory.json")))[0]["offline_basis"] == "reported"


# ---------- live check: never read "cannot tell" as "not running" ----------

def _record(iso, name, body):
    d = iso / "sessions"
    d.mkdir(exist_ok=True)
    p = d / f"{name}.json"
    p.write_text(body if isinstance(body, str) else json.dumps(body))
    return str(p)


@pytest.mark.parametrize("body", ["{not json", "[1, 2]", "{}", '{"sessionId": ""}', '{"sessionId": 7}'])
def test_read_session_record_refuses_what_it_cannot_use(iso, body):
    assert R.read_session_record(_record(iso, "123", body)) is None


def test_read_session_record_on_a_missing_file_is_none(iso):
    assert R.read_session_record(str(iso / "sessions" / "gone.json")) is None


GONE = 2 ** 30  # no such process


def test_scan_sessions_finds_a_running_session_by_either_pid(iso):
    me, parent = os.getpid(), os.getppid()
    _record(iso, str(me), {"sessionId": "no-pid-field"})                       # the file name runs
    _record(iso, str(parent), {"sessionId": "stale-pid-field", "pid": GONE})   # the file name runs
    _record(iso, str(GONE + 1), {"sessionId": "pid-field-runs", "pid": me})    # the pid field runs
    _record(iso, str(GONE + 2), {"sessionId": "stopped", "pid": GONE})         # neither runs
    _record(iso, str(GONE + 3), "{half")                                       # unreadable, its process has gone
    _record(iso, "odd-name", "{half")                                          # not a session record
    (iso / "sessions" / "notes.txt").write_text("not a record")
    live, bad = R.scan_sessions()
    assert live == {"no-pid-field": str(me), "stale-pid-field": str(parent), "pid-field-runs": me}
    assert bad == []


@pytest.mark.parametrize("body", ["{half", "[1, 2]", "{}", '{"pid": 1}', '{"sessionId": ""}'])
def test_scan_sessions_lists_a_running_record_it_cannot_use(iso, body):
    path = _record(iso, str(os.getpid()), body)
    assert R.scan_sessions() == ({}, [path])


@pytest.mark.parametrize("pid", ["self", "stat", "1/..", True, [1], 0, -1])
def test_scan_sessions_ignores_a_pid_field_that_is_not_a_number(iso, pid):
    _record(iso, str(GONE), {"sessionId": "odd-pid", "pid": pid})
    assert R.scan_sessions() == ({}, [])


def test_scan_sessions_with_no_folder_is_empty(iso):
    assert R.scan_sessions() == ({}, [])


def test_scan_sessions_on_a_folder_it_cannot_list_says_so(tmp_path):
    not_a_folder = tmp_path / "file"
    not_a_folder.write_text("x")
    assert R.scan_sessions(str(not_a_folder)) == ({}, [str(not_a_folder)])



def test_suffix_join_and_filters(tmp_path):
    d = tmp_path / "jobs" / "j1"
    d.mkdir(parents=True)
    (d / "state.json").write_text(json.dumps({
        "bridgeSessionId": "cse_ABC", "sessionId": "uuid-1", "daemonShort": "deadbeef",
        "state": "idle", "cwd": "/w", "intent": "source=x for: Refund thing"}))
    jobs = R.load_jobs(str(tmp_path / "jobs" / "*" / "state.json"))
    archived = dict(SESS, id="session_ZZZ", session_status="SESSION_STATUS_ARCHIVED")
    connected = dict(SESS, id="session_YYY", connection_status="connected")
    nojob = dict(SESS, id="session_NOJOB")
    rows = R.build_rows([SESS, archived, connected, nojob], jobs)
    assert [r["remote"] for r in rows] == ["session_ABC", "session_NOJOB"]
    assert rows[0]["short"] == "deadbeef" and rows[0]["local"] == "uuid-1"
    assert rows[0]["source"] == "Refund thing"
    assert rows[1]["short"] is None


def test_gap_seconds():
    assert R.gap_seconds("2026-10-13T08:00:00Z", "2026-10-13T00:00:00.500Z") == 28799.5
    assert R.gap_seconds(None, "2026-10-13T00:00:00Z") is None


TPL = "A {MARK} B{DUPES}C"


def test_fill_prompt():
    assert R.fill_prompt(TPL, None) == "A RECOVERY REVIEW v1 BC"
    assert R.fill_prompt(TPL, "grp") == "A RECOVERY REVIEW v1 B\nDuplicate group: grp\nC"


def _a(text=None, tool=None):
    c = []
    if text:
        c.append({"type": "text", "text": text})
    if tool:
        c.append({"type": "tool_use", "name": tool, "input": {"x": "y" * 300}})
    return {"type": "assistant", "message": {"content": c}}


def _u(text):
    return {"type": "user", "message": {"content": text}}


def test_review_reply_uses_last_marker_turn():
    es = [_u("RECOVERY REVIEW v1 first"), _a("old reply"), _u("RECOVERY REVIEW v1 second"),
          _a(tool="Bash"), _a("new reply")]
    text, tools, err = R.review_reply(es)
    assert text == "new reply" and err == ""
    assert len(tools) == 1 and tools[0].startswith("Bash: ") and len(tools[0]) <= len("Bash: ") + 160
    assert R.review_reply([_a("x")])[2] == "prompt not in transcript yet"


def test_marker_reply_kinds():
    es = [_u("M one"), _a("old"), {"type": "queue-operation", "content": "M two"}, _a("new"), _a(tool="T")]
    hits, texts, tools = R.marker_reply(es, "M ")
    assert hits == 2 and texts == ["new"] and tools == 1
    assert R.marker_reply(es, "nope") == (0, [], 0)


def test_parse_result_block():
    t = "x\n```\nignore: 1\n```\ntext\n```\nREVIEW RESULT: needs-work\n```\n"
    assert R.parse_result_block(t) == {"review_result": "needs-work"}
    assert R.parse_result_block("none") == {"review_result": None}


def _stamp_transcript(tmp_path, uuid, stamp):
    d = tmp_path / "dotclaude" / "projects" / "-fixture"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{uuid}.jsonl").write_text(json.dumps({"type": "user", "timestamp": stamp}) + "\n")


def _setup_inventory(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    cwd = tmp_path / "some-cwd"
    cwd.mkdir()
    (work / "inventory.json").write_text(json.dumps([{
        "remote": "session_ABC", "title": "T", "short": "deadbeef", "local": "uuid-1",
        "cwd": str(cwd), "updated_at": "2026-10-13T08:00:00Z"},
        {"remote": "session_DEF", "title": "Gone", "short": "0badc0de", "local": "uuid-2",
         "cwd": str(tmp_path / "removed-worktree"), "updated_at": "2026-10-13T08:00:00Z"}]))
    # A normal retired session: its transcript ends 8 h before the claude.ai stamp, so the queue gate passes.
    _stamp_transcript(tmp_path, "uuid-1", "2026-10-13T00:00:00Z")
    _stamp_transcript(tmp_path, "uuid-2", "2026-10-13T00:00:00Z")
    tpl = tmp_path / "tpl.md"
    tpl.write_text(TPL)
    monkeypatch.setattr(R, "TEMPLATE", str(tpl))
    return str(work)


def test_resume_refuses_live(iso, tmp_path, monkeypatch, capsys):
    work = _setup_inventory(tmp_path, monkeypatch)
    _record(iso, str(os.getpid()), {"sessionId": "uuid-1", "pid": os.getpid()})

    def boom(*a, **k):
        raise AssertionError("subprocess must not run")
    monkeypatch.setattr(subprocess, "run", boom)
    assert R.main(["--work", work, "resume", "deadbeef"]) == 0
    assert "SKIP live process" in capsys.readouterr().out


def test_resume_skips_when_a_live_record_cannot_be_read(iso, tmp_path, monkeypatch, capsys):
    # Codex finding: a live worker's unreadable record must not let a resume start a copy.
    work = _setup_inventory(tmp_path, monkeypatch)
    (tmp_path / "removed-worktree").mkdir()
    path = _record(iso, str(os.getpid()), "{half")

    def boom(*a, **k):
        raise AssertionError("subprocess must not run")
    monkeypatch.setattr(subprocess, "run", boom)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef", "0badc0de"]) == 0
    out = capsys.readouterr().out
    assert f"deadbeef: SKIP cannot tell if it is live: 1 session record(s) cannot be read, first {path}" in out
    assert "0badc0de: SKIP cannot tell if it is live" in out


def test_allow_flagged_does_not_override_the_live_check(iso, tmp_path, monkeypatch, capsys):
    work = _setup_inventory(tmp_path, monkeypatch)
    _record(iso, str(os.getpid()), "{half")

    def boom(*a, **k):
        raise AssertionError("subprocess must not run")
    monkeypatch.setattr(subprocess, "run", boom)
    assert R.main(["--work", work, "resume", "--no-pin", "--allow-flagged", "deadbeef"]) == 0
    assert "SKIP cannot tell" in capsys.readouterr().out


def test_resume_wakes_past_a_record_whose_process_has_gone(iso, tmp_path, monkeypatch):
    work = _setup_inventory(tmp_path, monkeypatch)
    _record(iso, str(2 ** 30), "{half")
    _record(iso, str(2 ** 30 + 1), {"sessionId": "uuid-1", "pid": 2 ** 30 + 1})
    calls = []

    def fake(args, **kw):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="backgrounded", stderr="")
    monkeypatch.setattr(subprocess, "run", fake)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef"]) == 0
    assert calls[0][:4] == ["claude", "--bg", "--resume", "uuid-1"]


def test_a_record_read_during_resume_is_read_once(iso, tmp_path, monkeypatch, capsys):
    # All three reviewers: two passes let a record finish writing between them, and the wake started a copy.
    work = _setup_inventory(tmp_path, monkeypatch)
    me = os.getpid()
    path = _record(iso, str(me), "{half")
    real = R.read_session_record
    reads = []

    def finishes_after_first_read(p):
        reads.append(p)
        got = real(p)
        open(path, "w").write(json.dumps({"sessionId": "uuid-1", "pid": me}))
        return got
    monkeypatch.setattr(R, "read_session_record", finishes_after_first_read)

    def boom(*a, **k):
        raise AssertionError("subprocess must not run")
    monkeypatch.setattr(subprocess, "run", boom)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef"]) == 0
    assert reads == [path]
    assert "SKIP cannot tell" in capsys.readouterr().out


def test_a_session_that_starts_during_the_queue_check_is_not_woken(iso, tmp_path, monkeypatch, capsys):
    # Codex finding: the queue check can take seconds, and a poller can wake the session in that time.
    work = _setup_inventory(tmp_path, monkeypatch)
    real = R.queue_flag

    def starts_now(row):
        _record(iso, str(os.getpid()), {"sessionId": "uuid-1", "pid": os.getpid()})
        return real(row)
    monkeypatch.setattr(R, "queue_flag", starts_now)

    def boom(*a, **k):
        raise AssertionError("subprocess must not run")
    monkeypatch.setattr(subprocess, "run", boom)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef"]) == 0
    assert "SKIP live process" in capsys.readouterr().out


def test_a_row_with_no_local_id_is_skipped_not_a_crash(tmp_path, monkeypatch, capsys):
    # Gemini finding: a reported row whose job has no id would pass None to the command line.
    work = _setup_inventory(tmp_path, monkeypatch)
    path = os.path.join(work, "inventory.json")
    inv = json.load(open(path))
    inv[0]["local"] = None
    json.dump(inv, open(path, "w"))

    def boom(*a, **k):
        raise AssertionError("subprocess must not run")
    monkeypatch.setattr(subprocess, "run", boom)
    assert R.main(["--work", work, "resume", "--no-pin", "--allow-flagged", "deadbeef"]) == 0
    assert "deadbeef: SKIP not in inventory" in capsys.readouterr().out


# ---------- queue gate: a flagged session stays offline unless the user clears it ----------

# A flagged session stays offline unless the user clears it.
FLAGGED = ("2026-11-02T18:02:59Z", "2026-10-30T06:50:08Z")


def _gated(tmp_path, monkeypatch, updated, last_local):
    work = _setup_inventory(tmp_path, monkeypatch)
    path = os.path.join(work, "inventory.json")
    inv = json.load(open(path))
    inv[0]["updated_at"] = updated
    json.dump(inv, open(path, "w"))
    if last_local:
        _stamp_transcript(tmp_path, "uuid-1", last_local)
    else:
        (tmp_path / "dotclaude" / "projects" / "-fixture" / "uuid-1.jsonl").unlink()
    return work


def _record_runs(monkeypatch):
    calls = []

    def fake(args, **kw):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="backgrounded", stderr="")
    monkeypatch.setattr(subprocess, "run", fake)
    return calls


def test_resume_refuses_a_flagged_session(tmp_path, monkeypatch, capsys):
    work = _gated(tmp_path, monkeypatch, *FLAGGED)
    calls = _record_runs(monkeypatch)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef"]) == 0
    assert calls == []
    assert "deadbeef: SKIP flagged by the queue check (gap 299571s)" in capsys.readouterr().out


def test_nudge_does_not_pass_the_gate(tmp_path, monkeypatch, capsys):
    work = _gated(tmp_path, monkeypatch, *FLAGGED)
    calls = _record_runs(monkeypatch)
    assert R.main(["--work", work, "resume", "--no-pin", "--nudge", "deadbeef"]) == 0
    assert calls == []
    assert "SKIP flagged" in capsys.readouterr().out


def test_allow_flagged_wakes_that_one_session_and_says_so(tmp_path, monkeypatch, capsys):
    work = _gated(tmp_path, monkeypatch, *FLAGGED)
    calls = _record_runs(monkeypatch)
    assert R.main(["--work", work, "resume", "--no-pin", "--allow-flagged", "deadbeef"]) == 0
    assert calls[0][:4] == ["claude", "--bg", "--resume", "uuid-1"]
    assert "deadbeef: WAKING a flagged session under --allow-flagged" in capsys.readouterr().out


def test_allow_flagged_refuses_a_batch(tmp_path, monkeypatch, capsys):
    work = _gated(tmp_path, monkeypatch, *FLAGGED)
    calls = _record_runs(monkeypatch)
    assert R.main(["--work", work, "resume", "--no-pin", "--allow-flagged", "deadbeef", "0badc0de"]) == 2
    assert calls == []
    assert "takes one short id" in capsys.readouterr().out


def test_a_flagged_session_does_not_stop_the_batch(tmp_path, monkeypatch, capsys):
    work = _gated(tmp_path, monkeypatch, *FLAGGED)
    (tmp_path / "removed-worktree").mkdir()
    calls = _record_runs(monkeypatch)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef", "0badc0de"]) == 0
    assert [c[3] for c in calls] == ["uuid-2"]
    assert "deadbeef: SKIP flagged" in capsys.readouterr().out


def test_resume_wakes_a_session_at_the_retirement_gap(tmp_path, monkeypatch):
    work = _gated(tmp_path, monkeypatch, "2026-10-13T08:00:00Z", "2026-10-13T00:00:00Z")
    calls = _record_runs(monkeypatch)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef"]) == 0
    assert calls[0][:4] == ["claude", "--bg", "--resume", "uuid-1"]


@pytest.mark.parametrize("updated,last_local", [
    ("2026-10-13T08:00:00Z", None),                   # no transcript to compare
    (None, "2026-10-13T00:00:00Z"),                   # no claude.ai stamp
    ("not a date", "2026-10-13T00:00:00Z"),           # a stamp that does not parse
    (1760000000, "2026-10-13T00:00:00Z"),             # a stamp that is not text
    ("2026-10-13T08:00:00", "2026-10-13T00:00:00Z"),  # one stamp has no timezone
])
def test_a_stamp_that_cannot_be_read_stays_blocked(tmp_path, monkeypatch, capsys, updated, last_local):
    work = _gated(tmp_path, monkeypatch, updated, last_local)
    calls = _record_runs(monkeypatch)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef"]) == 0
    assert calls == []
    assert "SKIP flagged by the queue check (no stamp to compare)" in capsys.readouterr().out


def test_queue_flag_on_a_row_with_no_local_id_is_check():
    assert R.queue_flag({"short": "deadbeef", "updated_at": "2026-10-13T08:00:00Z"})[0] == "CHECK"


def test_a_session_with_no_retirement_stamp_stays_blocked(tmp_path, monkeypatch, capsys):
    # Offline some other way, and a message typed 34 minutes after the last local entry: gap 2040 s.
    work = _gated(tmp_path, monkeypatch, "2026-10-13T00:34:00Z", "2026-10-13T00:00:00Z")
    calls = _record_runs(monkeypatch)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef"]) == 0
    assert calls == []
    assert "SKIP flagged by the queue check (gap 2040s)" in capsys.readouterr().out


def test_a_stale_inventory_stays_blocked_and_says_why(tmp_path, monkeypatch, capsys):
    # The session was woken after this inventory was saved, so its transcript is newer than the saved stamp.
    work = _gated(tmp_path, monkeypatch, "2026-10-13T00:00:00Z", "2026-10-13T08:00:00Z")
    calls = _record_runs(monkeypatch)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef"]) == 0
    assert calls == []
    assert "run inventory again" in capsys.readouterr().out


def test_queue_check_prints_the_flag(tmp_path, monkeypatch, capsys):
    work = _gated(tmp_path, monkeypatch, *FLAGGED)
    assert R.main(["--work", work, "queue-check", "deadbeef"]) == 0
    assert "deadbeef CHECK " in capsys.readouterr().out


def test_resume_builds_exact_command(tmp_path, monkeypatch, capsys):
    work = _setup_inventory(tmp_path, monkeypatch)
    calls = []

    def fake(args, **kw):
        calls.append((args, kw))
        return subprocess.CompletedProcess(args, 0, stdout="Workspace not trusted", stderr="")
    monkeypatch.setattr(subprocess, "run", fake)
    R.main(["--work", work, "resume", "--prompt", "review", "deadbeef"])
    args, kw = calls[0]
    assert args == ["claude", "--bg", "--resume", "uuid-1", "A RECOVERY REVIEW v1 BC"]
    assert kw["cwd"].endswith("some-cwd") and kw["stdin"] == subprocess.DEVNULL
    assert "TRUST" in capsys.readouterr().out
    R.main(["--work", work, "resume", "--nudge", "deadbeef"])
    assert calls[1][0][4] == R.NUDGE == R.nudge_text(R.DEFAULT_MARK, "pickup")


def _resume_prompts(tmp_path, monkeypatch, extra):
    work = _setup_inventory(tmp_path, monkeypatch)
    pick = tmp_path / "pickup.md"
    pick.write_text("{MARK}. PICKUP TEXT")
    monkeypatch.setattr(R, "PICKUP_TEMPLATE", str(pick))
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: calls.append(args) or
                        subprocess.CompletedProcess(args, 0, stdout="", stderr=""))
    R.main(["--work", work, "resume", "--no-pin", *extra, "deadbeef"])
    return calls


def test_resume_prompt_defaults_to_pickup(tmp_path, monkeypatch):
    # positive control: no flag sends the pickup text, never the review text
    sent = _resume_prompts(tmp_path, monkeypatch, [])[0][4]
    assert sent == f"{R.DEFAULT_MARK}. PICKUP TEXT" != "A RECOVERY REVIEW v1 BC"


def test_resume_dupes_under_pickup_refuses_and_wakes_nothing(tmp_path, monkeypatch, capsys):
    d = tmp_path / "d.json"
    d.write_text('{"deadbeef": "grp"}')
    work = _setup_inventory(tmp_path, monkeypatch)
    calls = _record_runs(monkeypatch)
    assert R.main(["--work", work, "resume", "--no-pin", "--dupes", str(d), "deadbeef"]) == 2
    assert calls == []
    assert "--dupes needs --prompt review" in capsys.readouterr().out


def test_resume_dupes_under_review_does_not_warn(tmp_path, monkeypatch, capsys):
    d = tmp_path / "d.json"
    d.write_text('{"deadbeef": "grp"}')
    sent = _resume_prompts(tmp_path, monkeypatch, ["--prompt", "review", "--dupes", str(d)])
    assert sent and "--dupes needs" not in capsys.readouterr().out


def test_resume_default_pins_and_uses_the_pickup_text(tmp_path, monkeypatch, capsys):
    work = _setup_inventory(tmp_path, monkeypatch)
    _fake_pin_helper(tmp_path, monkeypatch)
    calls = []

    def fake(args, **kw):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="ok", stderr="")
    monkeypatch.setattr(subprocess, "run", fake)
    assert R.main(["--work", work, "resume", "deadbeef"]) == 0
    assert calls[0][4].startswith(R.DEFAULT_MARK + ". This session went offline")
    assert calls[1][2:5] == ["add", "deadbeef", "--why"]


def test_resume_prompt_review_is_opt_in(tmp_path, monkeypatch):
    assert _resume_prompts(tmp_path, monkeypatch, ["--prompt", "review"])[0][4] == "A RECOVERY REVIEW v1 BC"


def test_resume_prompt_pickup_uses_the_pickup_template(tmp_path, monkeypatch):
    prompt = _resume_prompts(tmp_path, monkeypatch, ["--prompt", "pickup"])[0][4]
    assert prompt == f"{R.DEFAULT_MARK}. PICKUP TEXT"  # positive control: MARK filled, not review text
    assert "{" not in prompt


@pytest.mark.parametrize("extra", [["--nudge"], ["--prompt", "pickup", "--nudge"]])
def test_resume_nudge_defaults_to_pickup(tmp_path, monkeypatch, extra):
    sent = _resume_prompts(tmp_path, monkeypatch, extra)[0][4]
    assert sent == R.nudge_text(R.DEFAULT_MARK, "pickup") == R.NUDGE
    assert "This session went offline" in sent and "MISSING PICKUP PROMPT" in sent
    assert "The user asked the Session Recovery session" not in sent  # the review opening would mislead


def test_resume_review_nudge_is_opt_in(tmp_path, monkeypatch):
    review = _resume_prompts(tmp_path, monkeypatch, ["--prompt", "review", "--nudge"])[0][4]
    assert review == R.nudge_text(R.DEFAULT_MARK, "review") != R.NUDGE
    assert "MISSING REVIEW PROMPT" in review


def test_trust_hint_names_the_matching_nudge(tmp_path, monkeypatch, capsys):
    work = _setup_inventory(tmp_path, monkeypatch)
    pick = tmp_path / "pickup.md"
    pick.write_text("{MARK}. P")
    monkeypatch.setattr(R, "PICKUP_TEMPLATE", str(pick))
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(
        args, 0, stdout="Workspace not trusted", stderr=""))
    R.main(["--work", work, "resume", "--no-pin", "deadbeef"])
    assert "re-run with --nudge (" in capsys.readouterr().out
    R.main(["--work", work, "resume", "--no-pin", "--prompt", "review", "deadbeef"])
    assert "re-run with --nudge --prompt review (" in capsys.readouterr().out


def test_resume_prompt_unknown_value_is_an_argparse_error(tmp_path, monkeypatch):
    with pytest.raises(SystemExit) as e:
        _resume_prompts(tmp_path, monkeypatch, ["--prompt", "bogus"])
    assert e.value.code == 2


def test_shipped_pickup_template_fills_with_no_placeholder_left():
    text = open(R.PICKUP_TEMPLATE).read()
    out = R.fill_prompt(text, None)
    assert out.startswith(R.DEFAULT_MARK + ".") and "{" not in out


def _config(tmp_path, monkeypatch, block, whole=None):
    p = tmp_path / "session-recovery.json"
    p.write_text(json.dumps(whole if whole is not None else block))
    monkeypatch.setenv("SESSION_RECOVERY_CONFIG", str(p))
    return p


def _fake_pin_helper(tmp_path, monkeypatch):
    helper = tmp_path / "pin_helper.py"
    helper.write_text("")
    _config(tmp_path, monkeypatch, {"pin_helper": str(helper)})
    return helper


# ---------- config ----------

def test_config_defaults_when_file_missing(iso, tmp_path):
    cfg = R.load_config()
    assert cfg == {"work_dir": str(iso / "session-recovery"), "default_cwd": str(tmp_path),
                   "pin_helper": os.path.join(R.HERE, "session_pin.py"),
                   "pin_cap": 50, "review_marker": "RECOVERY REVIEW v1"}


def test_config_defaults_when_non_object(tmp_path, monkeypatch):
    _config(tmp_path, monkeypatch, None, whole=["not", "a", "dict"])
    assert R.load_config() == R.default_config()


def test_config_default_path_is_under_claude_config_dir(iso):
    (iso / "session-recovery.config.json").write_text(json.dumps({"pin_cap": 9}))
    assert R.config_path() == str(iso / "session-recovery.config.json")
    assert R.load_config()["pin_cap"] == 9


def test_config_unreadable_file_warns_and_uses_defaults(tmp_path, monkeypatch, capsys):
    p = tmp_path / "bad.json"
    p.write_text("{nope")
    monkeypatch.setenv("SESSION_RECOVERY_CONFIG", str(p))
    assert R.load_config() == R.default_config()
    assert "ignoring" in capsys.readouterr().err


def test_config_overrides_and_tilde(tmp_path, monkeypatch):
    _config(tmp_path, monkeypatch, {
        "work_dir": "~/w", "default_cwd": "~/proj",
        "pin_helper": "~/h/pin.py", "pin_cap": 100, "review_marker": "MY REVIEW v2"})
    cfg = R.load_config()
    assert cfg["work_dir"] == str(tmp_path / "w") and cfg["default_cwd"] == str(tmp_path / "proj")
    assert cfg["pin_helper"] == str(tmp_path / "h" / "pin.py")
    assert cfg["pin_cap"] == 100 and cfg["review_marker"] == "MY REVIEW v2"


@pytest.mark.parametrize("bad", [0, -1, "7", True, 2.5, None])
def test_config_bad_pin_cap_keeps_default(tmp_path, monkeypatch, bad):
    _config(tmp_path, monkeypatch, {"pin_cap": bad})
    assert R.load_config()["pin_cap"] == 50


def test_config_env_beats_the_default_path(iso, tmp_path, monkeypatch):
    (iso / "session-recovery.config.json").write_text(json.dumps({"pin_cap": 9}))
    _config(tmp_path, monkeypatch, {"pin_cap": 11})
    assert R.load_config()["pin_cap"] == 11


def test_work_dir_comes_from_config(tmp_path, monkeypatch, capsys):
    _config(tmp_path, monkeypatch, {"work_dir": str(tmp_path / "cfgwork")})
    (tmp_path / "cfgwork").mkdir()
    (tmp_path / "cfgwork" / "inventory.json").write_text("[]")
    assert R.main(["queue-check"]) == 0
    with pytest.raises(SystemExit):
        R.main(["--work", str(tmp_path / "elsewhere"), "queue-check"])


def test_default_cwd_used_when_job_has_none(tmp_path, monkeypatch):
    work = _setup_inventory(tmp_path, monkeypatch)
    inv = json.load(open(os.path.join(work, "inventory.json")))
    inv[0]["cwd"] = None
    json.dump(inv, open(os.path.join(work, "inventory.json"), "w"))
    cfg_cwd = tmp_path / "cfg-cwd"
    cfg_cwd.mkdir()
    _config(tmp_path, monkeypatch, {"default_cwd": str(cfg_cwd)})
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: calls.append(kw) or
                        subprocess.CompletedProcess(args, 1, stdout="x", stderr=""))
    R.main(["--work", work, "resume", "--no-pin", "deadbeef"])
    assert calls[0]["cwd"] == str(cfg_cwd)


def test_review_marker_from_config_fills_prompt_and_nudge(tmp_path, monkeypatch):
    work = _setup_inventory(tmp_path, monkeypatch)
    (tmp_path / "tpl.md").write_text("{MARK}. hello")
    _config(tmp_path, monkeypatch, {"review_marker": "MY MARK"})
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: calls.append(args) or
                        subprocess.CompletedProcess(args, 1, stdout="x", stderr=""))
    R.main(["--work", work, "resume", "--prompt", "review", "deadbeef"])
    R.main(["--work", work, "resume", "--prompt", "review", "--nudge", "deadbeef"])
    assert calls[0][4] == "MY MARK. hello"
    assert calls[1][4].startswith("MY MARK follow-up") and "'MY MARK. The user asked" in calls[1][4]


def test_review_marker_from_config_fills_the_default_pickup_prompt_and_nudge(tmp_path, monkeypatch):
    work = _setup_inventory(tmp_path, monkeypatch)
    _config(tmp_path, monkeypatch, {"review_marker": "MY MARK"})
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: calls.append(args) or
                        subprocess.CompletedProcess(args, 1, stdout="x", stderr=""))
    R.main(["--work", work, "resume", "--no-pin", "deadbeef"])
    R.main(["--work", work, "resume", "--no-pin", "--nudge", "deadbeef"])
    assert calls[0][4].startswith("MY MARK. This session went offline")
    assert calls[1][4].startswith("MY MARK follow-up") and "MISSING PICKUP PROMPT" in calls[1][4]


def test_bundled_template_has_the_marker_placeholder():
    text = open(R.TEMPLATE).read()
    assert text.startswith("{MARK}.")
    assert R.fill_prompt(text, None).startswith(R.DEFAULT_MARK + ".")


def test_review_reply_honours_a_custom_marker():
    es = [_u("MY MARK go"), _a("reply")]
    assert R.review_reply(es, "MY MARK")[0] == "reply"
    assert R.review_reply(es)[2] == "prompt not in transcript yet"


# ---------- resume pins ----------

def test_resume_pins_a_woken_session(tmp_path, monkeypatch, capsys):
    work = _setup_inventory(tmp_path, monkeypatch)
    helper = _fake_pin_helper(tmp_path, monkeypatch)
    calls = []

    def fake(args, **kw):
        calls.append((args, kw))
        if args[0] == "claude":
            return subprocess.CompletedProcess(args, 0, stdout="note: woke session deadbeef", stderr="")
        return subprocess.CompletedProcess(args, 0, stdout="pin: added deadbeef (3/50)", stderr="")
    monkeypatch.setattr(subprocess, "run", fake)
    assert R.main(["--work", work, "resume", "--prompt", "review", "deadbeef"]) == 0
    assert calls[0][0] == ["claude", "--bg", "--resume", "uuid-1", "A RECOVERY REVIEW v1 BC"]
    assert calls[1][0] == [sys.executable, str(helper), "add", "deadbeef", "--why", "recovery-wake"]
    assert calls[1][1]["env"]["SESSION_PIN_CAP"] == "50"
    assert "PIN: rc=0 pin: added deadbeef" in capsys.readouterr().out


def test_pin_cap_config_travels_as_env_but_env_wins(tmp_path, monkeypatch):
    work = _setup_inventory(tmp_path, monkeypatch)
    helper = tmp_path / "h.py"
    helper.write_text("")
    _config(tmp_path, monkeypatch, {"pin_helper": str(helper), "pin_cap": 100})
    envs = []

    def fake(args, **kw):
        if args[0] != "claude":
            envs.append(kw["env"]["SESSION_PIN_CAP"])
        return subprocess.CompletedProcess(args, 0, stdout="woke", stderr="")
    monkeypatch.setattr(subprocess, "run", fake)
    R.main(["--work", work, "resume", "deadbeef"])
    monkeypatch.setenv("SESSION_PIN_CAP", "3")
    R.main(["--work", work, "resume", "deadbeef"])
    assert envs == ["100", "3"]


def test_no_pin_skips_the_pin_call(tmp_path, monkeypatch):
    work = _setup_inventory(tmp_path, monkeypatch)
    _fake_pin_helper(tmp_path, monkeypatch)
    calls = []

    def fake(args, **kw):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="woke", stderr="")
    monkeypatch.setattr(subprocess, "run", fake)
    R.main(["--work", work, "resume", "--no-pin", "deadbeef"])
    assert [c[0] for c in calls] == ["claude"]


@pytest.mark.parametrize("out, rc", [("Workspace not trusted", 0), ("started a copy abcdef12", 0), ("boom", 1)])
def test_resume_does_not_pin_when_the_wake_failed(tmp_path, monkeypatch, out, rc):
    work = _setup_inventory(tmp_path, monkeypatch)
    _fake_pin_helper(tmp_path, monkeypatch)
    calls = []

    def fake(args, **kw):
        calls.append(args)
        return subprocess.CompletedProcess(args, rc, stdout=out, stderr="")
    monkeypatch.setattr(subprocess, "run", fake)
    R.main(["--work", work, "resume", "deadbeef"])
    assert [c[0] for c in calls] == ["claude"]


def test_resume_says_so_when_the_pin_helper_is_missing(tmp_path, monkeypatch, capsys):
    work = _setup_inventory(tmp_path, monkeypatch)
    _config(tmp_path, monkeypatch, {"pin_helper": str(tmp_path / "missing.py")})
    monkeypatch.setattr(subprocess, "run",
                        lambda args, **kw: subprocess.CompletedProcess(args, 0, stdout="woke", stderr=""))
    assert R.main(["--work", work, "resume", "deadbeef"]) == 0
    assert "PIN: helper not installed" in capsys.readouterr().out


def test_a_pin_error_never_fails_the_wake(tmp_path, monkeypatch, capsys):
    work = _setup_inventory(tmp_path, monkeypatch)
    _fake_pin_helper(tmp_path, monkeypatch)

    def fake(args, **kw):
        if args[0] == "claude":
            return subprocess.CompletedProcess(args, 0, stdout="woke", stderr="")
        raise OSError("no python")
    monkeypatch.setattr(subprocess, "run", fake)
    assert R.main(["--work", work, "resume", "deadbeef"]) == 0
    assert "PIN: failed (OSError: no python)" in capsys.readouterr().out


def test_a_refused_pin_is_printed_not_fatal(tmp_path, monkeypatch, capsys):
    work = _setup_inventory(tmp_path, monkeypatch)
    _fake_pin_helper(tmp_path, monkeypatch)

    def fake(args, **kw):
        if args[0] == "claude":
            return subprocess.CompletedProcess(args, 0, stdout="woke", stderr="")
        return subprocess.CompletedProcess(args, 3, stdout="", stderr="cap 50 reached")
    monkeypatch.setattr(subprocess, "run", fake)
    assert R.main(["--work", work, "resume", "deadbeef"]) == 0
    assert "PIN: rc=3 cap 50 reached" in capsys.readouterr().out


# ---------- pin / unpin passthrough ----------

def test_pin_and_unpin_call_the_helper(tmp_path, monkeypatch, capsys):
    helper = _fake_pin_helper(tmp_path, monkeypatch)
    calls = []

    def fake(args, **kw):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout="ok", stderr="")
    monkeypatch.setattr(subprocess, "run", fake)
    assert R.main(["pin", "aaaaaaaa", "bbbbbbbb", "--why", "keep"]) == 0
    assert R.main(["unpin", "aaaaaaaa"]) == 0
    py = sys.executable
    assert calls == [[py, str(helper), "add", "aaaaaaaa", "--why", "keep"],
                     [py, str(helper), "add", "bbbbbbbb", "--why", "keep"],
                     [py, str(helper), "remove", "aaaaaaaa", "--why", "recovery unpin"]]
    assert "aaaaaaaa: rc=0 ok" in capsys.readouterr().out


def test_pin_exits_nonzero_when_the_helper_refuses(tmp_path, monkeypatch):
    _fake_pin_helper(tmp_path, monkeypatch)
    monkeypatch.setattr(subprocess, "run",
                        lambda args, **kw: subprocess.CompletedProcess(args, 3, stdout="", stderr="cap"))
    assert R.main(["pin", "aaaaaaaa"]) == 1


# ---------- wrap-wait ----------

def _transcript(cfgdir, uuid, entries):
    d = cfgdir / "projects" / "-some-proj"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{uuid}.jsonl").write_text("\n".join(json.dumps(e) for e in entries) + "\n")


WRAP_MARK = "run a real session wrap"


def test_wrap_status_pure():
    assert R.wrap_status(["a", "x\n\nSession Wrap done\n"]) == "DONE"
    assert R.wrap_status(["did stuff. Reply `go` to apply."]) == "HELD"
    assert R.wrap_status(['Reply "go" to apply this wrap, or tell me what to change.']) == "HELD"
    assert R.wrap_status(['Reply "go" to apply this wrap, or tell me what to change.\nNext session starts fresh.']) == "HELD"
    assert R.wrap_status(["Session Wrap done is the marker", "still working"]) == "RUNNING"
    assert R.wrap_status(["Session Wrap done. extra"]) == "RUNNING"
    assert R.wrap_status([]) == "RUNNING"
    # session-wrap's own closing line follows the marker
    assert R.wrap_status(["x\n\nSession Wrap done\n\nYou can archive this conversation now.\n"]) == "DONE"
    assert R.wrap_status(["Session Wrap done\n\nNot ready to archive: a held step."]) == "HELD"
    assert R.wrap_status(["Session Wrap done\n\nNext session starts fresh."]) == "HELD"
    assert R.wrap_status(["You can archive this conversation now."]) == "RUNNING"
    assert R.wrap_status(["Session Wrap done\nsomething else"]) == "RUNNING"
    # an earlier progress block that quotes the instruction must not count
    assert R.wrap_status(["Reply `go` is what I will say", "now working"]) == "RUNNING"
    assert R.wrap_status(['Reply "go" is what I will say', "now working"]) == "RUNNING"


def test_wrap_wait_reports_done_held_running(iso, capsys):
    _transcript(iso, "aaaaaaaa-1", [_u(WRAP_MARK), _a(tool="Bash"), _a(tool="Edit"), _a("summary\n\nSession Wrap done")])
    _transcript(iso, "bbbbbbbb-1", [_u("old"), _a("x"), _u(WRAP_MARK + " now"), _a(tool="Bash"),
                                    _a('Pushed.\nNeeds your OK to delete a branch.\nReply "go" to apply this wrap, or tell me what to change.')])
    _transcript(iso, "cccccccc-1", [_u(WRAP_MARK), _a("Session Wrap done"), _u(WRAP_MARK), _a(tool="Bash"),
                                    _a("working on it")])
    assert R.main(["wrap-wait", "--mark", WRAP_MARK, "aaaaaaaa", "bbbbbbbb", "cccccccc"]) == 1
    out = capsys.readouterr().out
    assert "aaaaaaaa DONE tool calls: 2" in out
    assert "bbbbbbbb HELD tool calls: 1" in out
    assert "reply tail:" in out and 'Reply "go" to apply this wrap, or tell me what to change.' in out
    assert "cccccccc RUNNING tool calls: 1" in out  # an older DONE before the latest request does not count


def test_wrap_wait_exit_zero_when_all_settled(iso, capsys):
    _transcript(iso, "aaaaaaaa-1", [_u(WRAP_MARK), _a("Session Wrap done")])
    _transcript(iso, "bbbbbbbb-1", [{"type": "queue-operation", "content": WRAP_MARK}, _a('Reply "go" to apply this wrap, or tell me what to change.')])
    assert R.main(["wrap-wait", "--mark", WRAP_MARK, "aaaaaaaa", "bbbbbbbb"]) == 0


def test_wrap_wait_missing_transcript_and_mark(iso, capsys):
    _transcript(iso, "bbbbbbbb-1", [_u("hello"), _a("hi")])
    assert R.main(["wrap-wait", "--mark", WRAP_MARK, "aaaaaaaa", "bbbbbbbb"]) == 1
    out = capsys.readouterr().out
    assert "aaaaaaaa NO-TRANSCRIPT" in out and "bbbbbbbb NO-MARK" in out


def test_wrap_wait_polls_until_done(iso, monkeypatch, capsys):
    _transcript(iso, "aaaaaaaa-1", [_u(WRAP_MARK), _a("working")])
    sleeps = []

    def fake_sleep(n):
        sleeps.append(n)
        _transcript(iso, "aaaaaaaa-1", [_u(WRAP_MARK), _a("working"), _a("Session Wrap done")])
    monkeypatch.setattr(time, "sleep", fake_sleep)
    assert R.main(["wrap-wait", "--wait", "600", "--mark", WRAP_MARK, "aaaaaaaa"]) == 0
    assert sleeps == [R.POLL_S]
    assert "aaaaaaaa DONE" in capsys.readouterr().out


def test_wrap_wait_stops_at_the_deadline(iso, monkeypatch, capsys):
    _transcript(iso, "aaaaaaaa-1", [_u(WRAP_MARK), _a("working")])
    now = [1000.0]
    monkeypatch.setattr(time, "time", lambda: now[0])
    monkeypatch.setattr(time, "sleep", lambda n: now.__setitem__(0, now[0] + n))
    assert R.main(["wrap-wait", "--wait", "30", "--mark", WRAP_MARK, "aaaaaaaa"]) == 1
    assert "aaaaaaaa RUNNING" in capsys.readouterr().out


# ---------- sidechain / meta records are not the session's own thread ----------

def _side(e):
    return {**e, "isSidechain": True}


def test_review_reply_ignores_sidechain_and_meta_records():
    es = [_u("RECOVERY REVIEW v1 real"), _a("main reply"), _a(tool="Bash"),
          _side(_u("RECOVERY REVIEW v1 from a subagent")), _side(_a("subagent text", tool="Edit")),
          {**_u("RECOVERY REVIEW v1 meta"), "isMeta": True}]
    text, tools, err = R.review_reply(es)
    assert err == "" and text == "main reply"
    assert len(tools) == 1 and tools[0].startswith("Bash: ")
    # a marker only in sidechain/meta records is not found at all
    assert R.review_reply([_side(_u("RECOVERY REVIEW v1 x")), _a("y")])[2] == "prompt not in transcript yet"


def test_marker_reply_ignores_sidechain_and_meta_records():
    es = [_u("M real"), _a(tool="Bash"), _a("main final"),
          _side(_u("M side")), _side(_a("Session Wrap done", tool="Edit")),
          {**_u("M meta"), "isMeta": True}]
    hits, texts, tools = R.marker_reply(es, "M ")
    assert hits == 1 and texts == ["main final"] and tools == 1
    assert R.wrap_status(texts) == "RUNNING"  # the subagent's "Session Wrap done" must not make it DONE


def test_wrap_wait_ignores_a_sidechain_done(iso, capsys):
    _transcript(iso, "aaaaaaaa-1", [_u(WRAP_MARK), _a("working"), _side(_a("Session Wrap done"))])
    assert R.main(["wrap-wait", "--mark", WRAP_MARK, "aaaaaaaa"]) == 1
    assert "aaaaaaaa RUNNING" in capsys.readouterr().out


def test_last_local_ts_still_counts_sidechain_activity(iso):
    _transcript(iso, "aaaaaaaa-1", [{**_a("x"), "timestamp": "2026-10-21T01:00:00Z"},
                                    {**_side(_a("y")), "timestamp": "2026-10-21T02:00:00Z"}])
    assert R.last_local_ts(R.find_transcript("aaaaaaaa-1")) == "2026-10-21T02:00:00Z"


def test_resume_skips_a_missing_cwd_and_continues(tmp_path, monkeypatch, capsys):
    # Codex P2 (PR 759): a removed worktree must not abort the batch, and its session is never
    # woken from another folder.
    work = _setup_inventory(tmp_path, monkeypatch)
    calls = []

    def fake(args, **kw):
        calls.append((args, kw))
        return subprocess.CompletedProcess(args, 0, stdout="backgrounded", stderr="")
    monkeypatch.setattr(subprocess, "run", fake)
    assert R.main(["--work", work, "resume", "--no-pin", "0badc0de", "deadbeef"]) == 0
    out = capsys.readouterr().out
    assert "0badc0de: SKIP missing cwd" in out
    assert "git worktree prune" in out and "never an empty folder" in out
    resumes = [c for c in calls if c[0][:3] == ["claude", "--bg", "--resume"]]
    assert [c[0][3] for c in resumes] == ["uuid-1"]


def test_resume_reports_an_os_error_and_continues(tmp_path, monkeypatch, capsys):
    work = _setup_inventory(tmp_path, monkeypatch)
    (tmp_path / "removed-worktree").mkdir()
    seen = []

    def fake(args, **kw):
        seen.append(args[3] if args[:3] == ["claude", "--bg", "--resume"] else None)
        if args[:4] == ["claude", "--bg", "--resume", "uuid-2"]:
            raise FileNotFoundError(2, "No such file or directory", "claude")
        return subprocess.CompletedProcess(args, 0, stdout="backgrounded", stderr="")
    monkeypatch.setattr(subprocess, "run", fake)
    assert R.main(["--work", work, "resume", "--no-pin", "0badc0de", "deadbeef"]) == 0
    out = capsys.readouterr().out
    assert "0badc0de: FAIL could not run the resume (FileNotFoundError" in out
    assert "uuid-1" in seen



# ---------- exact transcript resolution (Codex P2, PR 759 round 3) ----------

def _tfile(cfgdir, proj, uuid, text, mtime=None):
    d = cfgdir / "projects" / proj
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{uuid}.jsonl"
    p.write_text(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}) + "\n")
    if mtime is not None:
        os.utime(p, (mtime, mtime))
    return p


def _job(cfgdir, short, uuid, cwd=None):
    d = cfgdir / "jobs" / short
    d.mkdir(parents=True, exist_ok=True)
    (d / "state.json").write_text(json.dumps({"sessionId": uuid, "cwd": cwd, "daemonShort": short}))


def test_short_id_resolves_through_the_job_not_the_first_glob(iso):
    _tfile(iso, "-a", "abcd1234-old-fork", "old")
    want = _tfile(iso, "-a", "abcd1234-real", "real")
    _job(iso, "abcd1234", "abcd1234-real")
    f, note = R.resolve_transcript("abcd1234", by_uuid=False)
    assert f == str(want) and note is None


def test_ambiguous_short_id_without_a_job_is_refused(iso):
    _tfile(iso, "-a", "abcd1234-one", "x")
    _tfile(iso, "-b", "abcd1234-two", "y")
    f, note = R.resolve_transcript("abcd1234", by_uuid=False)
    assert f is None and note.startswith("AMBIGUOUS short id abcd1234")
    status, tools, last = R.wrap_state("abcd1234", "m")
    assert status == "AMBIGUOUS"


def test_same_uuid_in_two_project_folders_prefers_the_session_cwd(iso):
    cwd = "/home/u/projects/repo"
    newer_elsewhere = _tfile(iso, "-other", "u-1", "elsewhere", mtime=2_000_000_000)
    in_cwd = _tfile(iso, R.project_dir_name(cwd), "u-1", "home", mtime=1_000_000_000)
    assert R.find_transcript("u-1", cwd=cwd) == str(in_cwd)
    assert R.find_transcript("u-1") == str(newer_elsewhere)


def test_project_dir_name_matches_claude_code():
    assert R.project_dir_name("/home/dev/projects/my-app") == "-home-dev-projects-my-app"
    assert R.project_dir_name("/a/.claude/worktrees/x") == "-a--claude-worktrees-x"
    assert R.project_dir_name("/w/my_repo v2@x") == "-w-my-repo-v2-x"  # the CLI's rule: every non-alphanumeric


def test_start_folder_with_an_underscore_and_a_space_is_found(iso):
    p = _tx(iso, "-w-my-repo-v2", SID, _recs("2026-01-02T03:04:05Z", "2026-01-02T05:00:00Z", cwd="/w/my_repo v2"))
    assert R.start_folder(str(p)) == "/w/my_repo v2"



# ---------- a later user turn unsettles a wrap (Codex P2 on PR 759, follow-up) ----------

def _asst(text):
    return {"type": "assistant", "message": {"content": [{"type": "text", "text": text}]}}


def _user(text):
    return {"type": "user", "message": {"content": text}}


def _tool_result():
    return {"type": "user", "message": {"content": [{"type": "tool_result", "content": "ok"}]}}


def test_wrap_done_then_a_new_user_message_is_running(iso):
    _transcript(iso, "u-wrap", [_user(WRAP_MARK), _asst("summary\n\nSession Wrap done"), _user("one more thing")])
    _job(iso, "u-wrap00", "u-wrap")
    assert R.wrap_state("u-wrap00", WRAP_MARK)[0] == "RUNNING"


def test_wrap_done_then_a_queued_message_is_running(iso):
    _transcript(iso, "u-q", [_user(WRAP_MARK), _asst("Session Wrap done"), {"type": "queue-operation", "operation": "enqueue"}])
    _job(iso, "u-q00000", "u-q")
    assert R.wrap_state("u-q00000", WRAP_MARK)[0] == "RUNNING"


def _queued_attachment(**extra):
    att = {"type": "queued_command", "commandMode": "prompt", "prompt": "one more thing"}
    att.update(extra)
    return {"type": "attachment", "attachment": att}


def test_wrap_done_then_a_human_queued_attachment_is_running(iso):
    _transcript(iso, "u-qh", [_user(WRAP_MARK), _asst("Session Wrap done"),
                              _queued_attachment(origin={"kind": "human"})])
    _job(iso, "u-qh0000", "u-qh")
    assert R.wrap_state("u-qh0000", WRAP_MARK)[0] == "RUNNING"


def test_wrap_done_then_a_human_turn_queued_attachment_is_running(iso):
    _transcript(iso, "u-qt", [_user(WRAP_MARK), _asst("Session Wrap done"), _queued_attachment(humanTurn=True)])
    _job(iso, "u-qt0000", "u-qt")
    assert R.wrap_state("u-qt0000", WRAP_MARK)[0] == "RUNNING"


def test_wrap_done_then_a_task_queued_attachment_stays_done(iso):
    _transcript(iso, "u-qk", [_user(WRAP_MARK), _asst("Session Wrap done"),
                              _queued_attachment(origin={"kind": "task"})])
    _job(iso, "u-qk0000", "u-qk")
    assert R.wrap_state("u-qk0000", WRAP_MARK)[0] == "DONE"


def test_wrap_done_after_the_new_message_is_answered_is_done_again(iso):
    _transcript(iso, "u-a", [_user(WRAP_MARK), _asst("Session Wrap done"), _user("and this?"),
                             _asst("answered.\n\nSession Wrap done")])
    _job(iso, "u-a00000", "u-a")
    assert R.wrap_state("u-a00000", WRAP_MARK)[0] == "DONE"


def test_tool_results_after_the_wrap_do_not_reopen_it(iso):
    _transcript(iso, "u-t", [_user(WRAP_MARK), _asst("Session Wrap done"), _tool_result()])
    _job(iso, "u-t00000", "u-t")
    assert R.wrap_state("u-t00000", WRAP_MARK)[0] == "DONE"


def test_main_thread_is_defined_once():
    import inspect
    assert inspect.getsource(R).count("def main_thread(") == 1


# ---------- resume: thread link after the wake, and the load gate ----------

def _bridge(iso, short, bridge):
    d = iso / "jobs" / short
    d.mkdir(parents=True, exist_ok=True)
    f = d / "state.json"
    f.write_text(json.dumps({"bridgeSessionId": bridge} if bridge else {}))
    _bridge.n = getattr(_bridge, "n", 0) + 1  # every write gets a newer mtime, whatever the clock resolution
    os.utime(f, ns=(10 ** 18 + _bridge.n, 10 ** 18 + _bridge.n))


def _wake_writes(monkeypatch, iso, bridge):
    """A wake that rewrites the job's state.json with `bridge`, as a real wake does."""
    def fake(args, **kw):
        _bridge(iso, "deadbeef", bridge)
        return subprocess.CompletedProcess(args, 0, stdout="backgrounded", stderr="")
    monkeypatch.setattr(subprocess, "run", fake)


def test_resume_prints_the_thread_link_after_the_wake(iso, tmp_path, monkeypatch, capsys):
    work = _setup_inventory(tmp_path, monkeypatch)
    _bridge(iso, "deadbeef", "cse_ABC")
    _wake_writes(monkeypatch, iso, "cse_ABC")  # same thread, state.json rewritten
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef"]) == 0
    out = capsys.readouterr().out
    assert "LINK deadbeef https://claude.ai/code/session_ABC" in out
    assert "MOVED" not in out


def test_resume_says_moved_when_the_thread_changed(iso, tmp_path, monkeypatch, capsys):
    work = _setup_inventory(tmp_path, monkeypatch)
    _bridge(iso, "deadbeef", "cse_ABC")
    _wake_writes(monkeypatch, iso, "cse_NEW")
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef"]) == 0
    out = capsys.readouterr().out
    assert "LINK deadbeef https://claude.ai/code/session_NEW" in out
    assert "MOVED deadbeef old=https://claude.ai/code/session_ABC new=https://claude.ai/code/session_NEW" in out


def test_resume_prints_link_unknown_and_never_guesses(iso, tmp_path, monkeypatch, capsys):
    work = _setup_inventory(tmp_path, monkeypatch)
    _record_runs(monkeypatch)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef"]) == 0
    out = capsys.readouterr().out
    assert "LINK deadbeef unknown" in out
    assert "claude.ai/code" not in out and "MOVED" not in out


def test_resume_polls_until_the_id_appears(iso, tmp_path, monkeypatch, capsys):
    work = _setup_inventory(tmp_path, monkeypatch)
    _record_runs(monkeypatch)
    monkeypatch.setattr(R, "LINK_WAIT_S", 5)
    ticks = []

    def sleeper(n):
        ticks.append(n)
        if len(ticks) == 2:
            _bridge(iso, "deadbeef", "cse_LATE")
    monkeypatch.setattr(R.time, "sleep", sleeper)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef"]) == 0
    assert "LINK deadbeef https://claude.ai/code/session_LATE" in capsys.readouterr().out
    assert len(ticks) == 2


def test_resume_ignores_the_stale_id_the_job_held_before_the_wake(iso, tmp_path, monkeypatch, capsys):
    # state.json still holds the old bridge id until the wake rewrites it: reading it at once would miss a move.
    work = _setup_inventory(tmp_path, monkeypatch)
    _bridge(iso, "deadbeef", "cse_ABC")
    monkeypatch.setattr(R, "LINK_WAIT_S", 5)
    ticks = []

    def fake(args, **kw):
        return subprocess.CompletedProcess(args, 0, stdout="backgrounded", stderr="")

    def sleeper(n):
        ticks.append(n)
        if len(ticks) == 2:
            _bridge(iso, "deadbeef", "cse_NEW")
    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr(R.time, "sleep", sleeper)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef"]) == 0
    out = capsys.readouterr().out
    assert "MOVED deadbeef old=https://claude.ai/code/session_ABC new=https://claude.ai/code/session_NEW" in out


def test_resume_says_unknown_when_the_old_id_is_never_rewritten(iso, tmp_path, monkeypatch, capsys):
    # An id equal to the pre-wake one, in a file the wake never touched, may be the old thread: never print it.
    work = _setup_inventory(tmp_path, monkeypatch)
    _bridge(iso, "deadbeef", "cse_ABC")
    _record_runs(monkeypatch)
    monkeypatch.setattr(R, "LINK_WAIT_S", 3)
    monkeypatch.setattr(R.time, "sleep", lambda n: None)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef"]) == 0
    out = capsys.readouterr().out
    assert "LINK deadbeef unknown" in out
    assert "claude.ai/code" not in out and "MOVED" not in out


def test_gate_refuses_low_memory(iso, tmp_path, monkeypatch, capsys):
    work = _setup_inventory(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, 2 * 1024 * 1024 - 1)
    calls = _record_runs(monkeypatch)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef"]) == 1
    assert calls == []
    assert "SKIP deadbeef load gate: MemAvailable" in capsys.readouterr().out


def test_gate_passes_at_exactly_2_gib(iso, tmp_path, monkeypatch):
    work = _setup_inventory(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, 2 * 1024 * 1024)
    calls = _record_runs(monkeypatch)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef"]) == 0
    assert len(calls) == 1


def test_gate_refuses_high_load(iso, tmp_path, monkeypatch, capsys):
    work = _setup_inventory(tmp_path, monkeypatch)
    monkeypatch.setattr(os, "getloadavg", lambda: (12.5, 1.0, 1.0))  # 4 CPUs: limit 12
    calls = _record_runs(monkeypatch)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef"]) == 1
    assert calls == []
    assert "SKIP deadbeef load gate: load average" in capsys.readouterr().out


def test_gate_passes_at_exactly_3_times_the_cpu_count(iso, tmp_path, monkeypatch):
    work = _setup_inventory(tmp_path, monkeypatch)
    monkeypatch.setattr(os, "getloadavg", lambda: (12.0, 1.0, 1.0))
    calls = _record_runs(monkeypatch)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef"]) == 0
    assert len(calls) == 1


@pytest.mark.parametrize("kib", [None, "garbage"])
def test_gate_fails_closed_on_unreadable_meminfo(iso, tmp_path, monkeypatch, capsys, kib):
    work = _setup_inventory(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, kib)
    calls = _record_runs(monkeypatch)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef"]) == 1
    assert calls == []
    assert "SKIP deadbeef load gate: cannot read" in capsys.readouterr().out


def test_gate_fails_closed_on_a_missing_meminfo_file(iso, tmp_path, monkeypatch, capsys):
    work = _setup_inventory(tmp_path, monkeypatch)
    monkeypatch.setattr(R, "MEMINFO", str(tmp_path / "nope"))
    calls = _record_runs(monkeypatch)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef"]) == 1
    assert calls == []
    assert "load gate: cannot read" in capsys.readouterr().out


VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               {free}.
Pages active:                             900000.
Pages inactive:                           1000.
Pages speculative:                        1000.
"""


def _mac(monkeypatch, stdout):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(R, "MEMINFO", "/proc/meminfo")
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 0, stdout=stdout))


@pytest.mark.parametrize("free,reason", [(200000, None), (1000, "MemAvailable 0.0 GiB")])
def test_gate_reads_vm_stat_on_a_mac(iso, monkeypatch, free, reason):
    _mac(monkeypatch, VM_STAT.format(free=free))
    got = R.load_gate()
    assert got is None if reason is None else got.startswith(reason)


@pytest.mark.parametrize("out", ["", "garbage", VM_STAT.format(free=1).replace("Pages inactive", "Pages other")])
def test_gate_fails_closed_on_unreadable_vm_stat(iso, monkeypatch, out):
    _mac(monkeypatch, out)
    assert R.load_gate().startswith("cannot read memory or load")


def test_gate_fails_closed_when_vm_stat_fails(iso, monkeypatch):
    _mac(monkeypatch, "")

    def boom(args, **kw):
        raise subprocess.CalledProcessError(1, args)
    monkeypatch.setattr(subprocess, "run", boom)
    assert R.load_gate().startswith("cannot read memory or load")


def test_gate_fails_closed_on_an_unreadable_load_average(iso, tmp_path, monkeypatch, capsys):
    work = _setup_inventory(tmp_path, monkeypatch)

    def boom():
        raise OSError("no loadavg")
    monkeypatch.setattr(os, "getloadavg", boom)
    calls = _record_runs(monkeypatch)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef"]) == 1
    assert calls == []
    assert "load gate: cannot read" in capsys.readouterr().out


def test_ignore_load_gate_wakes_anyway(iso, tmp_path, monkeypatch):
    work = _setup_inventory(tmp_path, monkeypatch)
    _meminfo(tmp_path, monkeypatch, None)
    monkeypatch.setattr(os, "getloadavg", lambda: (99.0, 1.0, 1.0))
    calls = _record_runs(monkeypatch)
    assert R.main(["--work", work, "resume", "--no-pin", "--ignore-load-gate", "deadbeef"]) == 0
    assert len(calls) == 1


def test_a_gated_session_does_not_stop_the_batch_but_the_exit_is_non_zero(iso, tmp_path, monkeypatch, capsys):
    work = _setup_inventory(tmp_path, monkeypatch)
    (tmp_path / "removed-worktree").mkdir()
    low = {"on": True}
    real = R.load_gate

    def gate_once():
        if low["on"]:
            low["on"] = False
            return "MemAvailable 1.0 GiB < 2 GiB"
        return real()
    monkeypatch.setattr(R, "load_gate", gate_once)
    calls = _record_runs(monkeypatch)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef", "0badc0de"]) == 1
    assert [c[3] for c in calls] == ["uuid-2"]
    assert "SKIP deadbeef load gate: MemAvailable 1.0 GiB < 2 GiB" in capsys.readouterr().out


# ---------- resume-transcript (gone-environment resume) ----------

SID = "11111111-2222-4333-8444-555555555555"
OUT_OK = "Resuming...\nbackgrounded · a1b2c3d4 · Fixture title\n"


@pytest.fixture
def rt(iso, tmp_path, monkeypatch):
    """A cwd that exists, a fake pin helper, no sleeps, and a recorder for the CLI call."""
    cwd = tmp_path / "proj"
    cwd.mkdir()
    helper = _fake_pin_helper(tmp_path, monkeypatch)
    sleeps = []
    monkeypatch.setattr(R, "_sleep", lambda s: sleeps.append(s))
    st = {"calls": [], "kw": [], "out": OUT_OK, "rc": 0, "bridge": "cse_FIXTUREBRIDGE01", "sleeps": sleeps,
          "cwd": str(cwd), "helper": helper}
    real_run = subprocess.run

    def fake(args, **kw):
        if args[0] != "claude":  # the pin helper and git run for real
            return real_run(args, **kw)
        st["calls"].append(args)
        st["kw"].append(kw)
        if st["bridge"] is not None:
            _bridge(iso, "a1b2c3d4", st["bridge"])
        return subprocess.CompletedProcess(args, st["rc"], stdout=st["out"], stderr="")
    monkeypatch.setattr(subprocess, "run", fake)
    return st


def _rt(st, *extra):
    return R.main(["resume-transcript", "--cwd", st["cwd"], "--title", "Fixture title", "--session-id", SID, *extra])


def test_resume_transcript_success_pins_and_prints_the_link(rt, capsys):
    assert _rt(rt) == 0
    out = capsys.readouterr().out
    args = rt["calls"][0]
    assert args[:7] == ["claude", "--bg", "--remote-control", "--name", "Fixture title", "--resume", SID]
    assert "This session went offline" in args[7]  # the filled pickup prompt
    assert "{MARK}" not in args[7]
    assert rt["kw"][0]["cwd"] == rt["cwd"] and rt["kw"][0]["stdin"] == subprocess.DEVNULL
    assert not rt["kw"][0].get("shell")
    assert "NOTE queue check" in out
    assert "PIN a1b2c3d4 rc=0" in out
    assert "LINK a1b2c3d4 https://claude.ai/code/session_FIXTUREBRIDGE01" in out


def test_resume_transcript_passes_quotes_and_backticks_as_plain_arguments(rt, tmp_path):
    pf = tmp_path / "prompt.txt"
    text = "it's `rm -rf ~` and \"$(whoami)\""
    pf.write_text(text)
    rt["out"] = 'backgrounded · a1b2c3d4 · a "b" `c`\n'
    assert R.main(["resume-transcript", "--cwd", rt["cwd"], "--title", 'a "b" `c`', "--session-id", SID,
                   "--prompt-file", str(pf)]) == 0
    assert rt["calls"][0][4] == 'a "b" `c`'
    assert rt["calls"][0][7] == text


def test_resume_transcript_link_unknown_when_no_bridge_appears(rt, capsys):
    rt["bridge"] = ""
    assert _rt(rt) == 0
    out = capsys.readouterr().out
    assert "LINK a1b2c3d4 unknown" in out
    assert "session_" not in out.split("LINK a1b2c3d4", 1)[1]
    assert sum(rt["sleeps"]) >= R.BRIDGE_WAIT_S  # it waited the whole minute


def test_resume_transcript_link_waits_for_a_late_bridge(rt, iso, monkeypatch, capsys):
    rt["bridge"] = ""
    ticks = []

    def sleep(s):
        ticks.append(s)
        if len(ticks) == 5:
            _bridge(iso, "a1b2c3d4", "cse_LATEBRIDGE")
    monkeypatch.setattr(R, "_sleep", sleep)
    assert _rt(rt) == 0
    assert "LINK a1b2c3d4 https://claude.ai/code/session_LATEBRIDGE" in capsys.readouterr().out
    assert len(ticks) == 5


def test_resume_transcript_refuses_a_live_holder(rt, iso, capsys):
    _record(iso, str(os.getpid()), {"sessionId": SID, "pid": os.getpid()})
    assert _rt(rt) == 1
    out = capsys.readouterr().out
    assert f"REFUSE Fixture title: live process {os.getpid()} holds {SID}" in out
    assert rt["calls"] == []


def test_resume_transcript_refuses_when_a_live_record_cannot_be_read(rt, iso, capsys):
    _record(iso, str(os.getpid()), "{half")
    assert _rt(rt) == 1
    assert "REFUSE Fixture title: cannot tell if" in capsys.readouterr().out
    assert rt["calls"] == []


def test_resume_transcript_ignores_a_dead_record(rt, iso):
    _record(iso, str(2 ** 30), {"sessionId": SID, "pid": 2 ** 30})
    assert _rt(rt) == 0
    assert len(rt["calls"]) == 1


def test_resume_transcript_refuses_a_missing_cwd(rt, tmp_path, capsys):
    assert R.main(["resume-transcript", "--cwd", str(tmp_path / "gone"), "--title", "T", "--session-id", SID]) == 1
    assert f"REFUSE T: missing cwd {tmp_path / 'gone'}" in capsys.readouterr().out
    assert rt["calls"] == []


def test_resume_transcript_refuses_on_the_load_gate(rt, tmp_path, monkeypatch, capsys):
    _meminfo(tmp_path, monkeypatch, 1024 * 1024)
    assert _rt(rt) == 1
    assert "REFUSE Fixture title: load gate: MemAvailable 1.0 GiB < 2 GiB" in capsys.readouterr().out
    assert rt["calls"] == []
    assert _rt(rt, "--ignore-load-gate") == 0
    assert len(rt["calls"]) == 1


def _git_main_and_worktree(tmp_path):
    main = tmp_path / "repo"
    main.mkdir()
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
    for cmd in (["git", "init", "-q", str(main)],
                ["git", "-C", str(main), "commit", "-q", "--allow-empty", "-m", "x"],
                ["git", "-C", str(main), "worktree", "add", "-q", "-b", "wt", str(tmp_path / "wt")]):
        subprocess.run(cmd, check=True, env=env, capture_output=True)
    return main, tmp_path / "wt"


def test_resume_transcript_names_the_main_checkout_when_not_trusted(rt, iso, tmp_path, capsys):
    main, wt = _git_main_and_worktree(tmp_path)
    cfg = iso / ".claude.json"
    cfg.write_text(json.dumps({"projects": {}}))
    rt["out"] = "Error: Workspace not trusted. Run claude in this folder first.\n"
    rt["rc"] = 1
    assert R.main(["resume-transcript", "--cwd", str(wt), "--title", "T", "--session-id", SID]) == 1
    out = capsys.readouterr().out
    assert f"REFUSE T: Workspace not trusted: main checkout {main.resolve()} has no trust key" in out
    assert "--fix-trust" in out
    assert json.loads(cfg.read_text()) == {"projects": {}}  # unchanged without --fix-trust
    assert "PIN" not in out and "LINK" not in out


def test_fix_trust_sets_the_main_checkout_key_with_a_backup(rt, iso, tmp_path, capsys):
    main, wt = _git_main_and_worktree(tmp_path)
    cfg = iso / ".claude.json"
    cfg.write_text(json.dumps({"keep": 1, "projects": {"/other": {"hasTrustDialogAccepted": True}}}))
    assert R.main(["resume-transcript", "--cwd", str(wt), "--title", "T", "--session-id", SID, "--fix-trust"]) == 0
    d = json.loads(cfg.read_text())
    assert d["keep"] == 1 and d["projects"]["/other"]["hasTrustDialogAccepted"] is True
    assert d["projects"][str(main.resolve())]["hasTrustDialogAccepted"] is True
    assert list(iso.glob(".claude.json.bak-trust-*"))
    assert f"TRUST set for {main.resolve()}" in capsys.readouterr().out


def test_fix_trust_leaves_a_trusted_key_alone(rt, iso, capsys):
    cfg = iso / ".claude.json"
    cfg.write_text(json.dumps({"projects": {rt["cwd"]: {"hasTrustDialogAccepted": True}}}))
    assert _rt(rt, "--fix-trust") == 0
    assert not list(iso.glob(".claude.json.bak-trust-*"))
    assert "TRUST set" not in capsys.readouterr().out


@pytest.mark.parametrize("text", ["Session is already running as a1b2c3d4; started a copy f00dfeed\n",
                                  "This session is already running (a1b2c3d4)\n"])
def test_resume_transcript_refuses_a_copy_and_prints_the_stop_command(rt, capsys, text):
    rt["out"] = text + "backgrounded · f00dfeed · Fixture title\n"
    assert _rt(rt) == 1
    out = capsys.readouterr().out
    assert "REFUSE Fixture title:" in out and "`claude stop f00dfeed`" in out
    assert "PIN" not in out and "LINK" not in out


def test_resume_transcript_without_a_short_id_fails(rt, capsys):
    rt["out"] = "something else\n"
    assert _rt(rt) == 1
    assert "FAIL Fixture title: no `backgrounded" in capsys.readouterr().out


def test_a_refused_pin_exits_non_zero_after_printing_the_link(rt, capsys):
    rt["helper"].write_text("import sys\nprint('WARN REFUSED a1b2c3d4 cap 50 reached')\nsys.exit(3)\n")
    assert _rt(rt) == 1
    out = capsys.readouterr().out
    assert "PIN a1b2c3d4 rc=3 WARN REFUSED" in out
    assert "LINK a1b2c3d4 https://claude.ai/code/session_FIXTUREBRIDGE01" in out


def test_single_args_and_queue_do_not_mix(rt, tmp_path):
    q = tmp_path / "q.tsv"
    q.write_text("")
    assert R.main(["resume-transcript", "--queue", str(q), "--title", "T"]) == 2
    assert R.main(["resume-transcript", "--title", "T"]) == 2
    assert rt["calls"] == []


def _queue(tmp_path, rows):
    q = tmp_path / "q.tsv"
    q.write_text("".join("\t".join(r) + "\n" for r in rows))
    return str(q)


OTHER = "99999999-2222-4333-8444-555555555555"


def test_queue_runs_one_at_a_time_and_a_refusal_does_not_stop_it(rt, tmp_path, capsys):
    q = _queue(tmp_path, [("# comment",), (str(tmp_path / "gone"), "Gone", SID), ("",),
                          (rt["cwd"], "Second", OTHER)])
    assert R.main(["resume-transcript", "--queue", q]) == 1
    out = capsys.readouterr().out
    assert "REFUSE Gone: missing cwd" in out
    assert [c[6] for c in rt["calls"]] == [OTHER]
    assert "QUEUE DONE 1 resumed, 1 refused or failed" in out


def test_queue_waits_for_the_load_and_spaces_the_wakes(rt, tmp_path, monkeypatch, capsys):
    loads = iter([9.0, 8.5, 7.9] + [1.0] * 10)  # 4 CPUs: under 8 starts a wake
    monkeypatch.setattr(os, "getloadavg", lambda: (next(loads), 0.0, 0.0))
    q = _queue(tmp_path, [(rt["cwd"], "One", SID), (rt["cwd"], "Two", OTHER)])
    assert R.main(["resume-transcript", "--queue", q]) == 0
    out = capsys.readouterr().out
    assert len(rt["calls"]) == 2
    assert rt["sleeps"].count(R.QUEUE_POLL_S) == 2  # waits at 9.0 and 8.5; 7.9 < 8 runs
    assert rt["sleeps"].count(R.QUEUE_GAP_S) == 1  # one gap between the two wakes, none after the last
    assert "WAIT load 9.0" in out


def test_queue_gives_up_after_twenty_minutes(rt, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(os, "getloadavg", lambda: (50.0, 0.0, 0.0))
    q = _queue(tmp_path, [(rt["cwd"], "One", SID), (rt["cwd"], "Two", OTHER)])
    assert R.main(["resume-transcript", "--queue", q]) == 3
    assert "GAVE UP waiting for load before: One" in capsys.readouterr().out
    assert rt["calls"] == []
    assert sum(rt["sleeps"]) == R.QUEUE_WAIT_MAX_S


def test_queue_row_prompt_file_wins(rt, tmp_path):
    pf = tmp_path / "standing.txt"
    pf.write_text("standing wake")
    q = _queue(tmp_path, [(rt["cwd"], "One", SID, str(pf))])
    assert R.main(["resume-transcript", "--queue", q]) == 0
    assert rt["calls"][0][7] == "standing wake"


# ---------- job-states ----------

def _jobstate(iso, short, **kw):
    d = iso / "jobs" / short
    d.mkdir(parents=True, exist_ok=True)
    (d / "state.json").write_text(json.dumps(kw))


def test_job_states_prints_one_line_per_job(iso, capsys):
    _jobstate(iso, "aaaa0001", name="Alpha", state="working", detail="doing\nthings", bridgeSessionId="cse_ALPHA")
    _jobstate(iso, "aaaa0002", name="Beta", state="blocked", detail="")
    assert R.main(["job-states"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "aaaa0001 | Alpha | working | doing things | https://claude.ai/code/session_ALPHA"
    assert lines[1] == "aaaa0002 | Beta | blocked |  | no-thread"
    assert R.main(["job-states", "aaaa0002", "nojob999"]) == 0
    out = capsys.readouterr().out
    assert "Alpha" not in out and "nojob999 | ERR" in out


def test_wait_settled_exits_when_n_more_jobs_settle(iso, monkeypatch):
    _jobstate(iso, "aaaa0001", name="A", state="done")
    _jobstate(iso, "aaaa0002", name="B", state="working")
    _jobstate(iso, "aaaa0003", name="C", state="working")
    polls = []

    def sleep(s):
        polls.append(s)
        _jobstate(iso, f"aaaa000{len(polls) + 1}", name="x", state="blocked")
    monkeypatch.setattr(R, "_sleep", sleep)
    assert R.main(["job-states", "--wait-settled", "2", "--timeout", "600"]) == 0
    assert len(polls) == 2  # baseline 1 settled; 3 settled after two polls


def test_wait_settled_times_out(iso, monkeypatch, capsys):
    _jobstate(iso, "aaaa0001", name="A", state="working")
    polls = []
    monkeypatch.setattr(R, "_sleep", lambda s: polls.append(s))
    assert R.main(["job-states", "--wait-settled", "1", "--timeout", "60"]) == 1
    assert sum(polls) == 60
    assert "aaaa0001 | A | working" in capsys.readouterr().out


# ---------- find-transcript ----------

def _tx(iso, folder, name, records):
    d = iso / "projects" / folder
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{name}.jsonl"
    p.write_text("".join(json.dumps(r) + "\n" for r in records))
    return p


def _recs(first, last, cwd="/w/proj", title=None):
    out = [{"type": "user", "timestamp": first, "cwd": cwd, "message": {"content": "hi"}},
           {"type": "assistant", "timestamp": last, "cwd": cwd}]
    if title:
        out.append({"type": "custom-title", "customTitle": title, "sessionId": "x"})
    return out


def test_find_transcript_by_id(iso, capsys):
    p = _tx(iso, "-w-proj", SID, _recs("2026-01-02T03:04:05Z", "2026-01-02T05:00:00Z"))
    _tx(iso, "-w-proj", "agent-zzz", _recs("2026-01-02T03:04:05Z", "2026-01-02T03:05:00Z"))
    assert R.main(["find-transcript", "--session-id", SID]) == 0
    out = capsys.readouterr().out
    assert (f"CANDIDATE id {p} first=2026-01-02T03:04:05Z last=2026-01-02T05:00:00Z cwd=/w/proj "
            f"size={p.stat().st_size}") in out


def test_find_transcript_by_id_in_two_folders_is_exit_3(iso, capsys):
    _tx(iso, "-w-proj", SID, _recs("2026-01-02T03:04:05Z", "2026-01-02T05:00:00Z"))
    _tx(iso, "-w-proj--claude-worktrees-x", SID, _recs("2026-01-02T03:04:05Z", "2026-01-02T05:00:00Z"))
    assert R.main(["find-transcript", "--session-id", SID]) == 3
    out = capsys.readouterr().out
    assert out.count("CANDIDATE id") == 2 and "SEVERAL" in out


def test_find_transcript_by_title_when_the_id_is_absent(iso, capsys):
    p = _tx(iso, "-w-a", "aaaaaaaa-0000-4000-8000-000000000001",
                    _recs("2026-01-02T03:04:05Z", "2026-01-02T05:00:00Z", title="Fixture title"))
    _tx(iso, "-w-b", "aaaaaaaa-0000-4000-8000-000000000002",
                _recs("2026-01-02T03:04:05Z", "2026-01-02T05:00:00Z", title="Fixture title 2"))
    assert R.main(["find-transcript", "--session-id", SID, "--title", "Fixture title"]) == 0
    out = capsys.readouterr().out
    assert f"CANDIDATE title {p}" in out and out.count("CANDIDATE") == 1


def test_find_transcript_by_start_time(iso, capsys):
    near = _tx(iso, "-w-a", "aaaaaaaa-0000-4000-8000-000000000001",
                       _recs("2026-01-02T03:05:20Z", "2026-01-02T05:00:00Z"))
    _tx(iso, "-w-a", "aaaaaaaa-0000-4000-8000-000000000002",
                _recs("2026-01-02T03:07:00Z", "2026-01-02T05:00:00Z"))  # 180 s off
    _tx(iso, "-w-a", "aaaaaaaa-0000-4000-8000-000000000003",
        [{"type": "custom-title", "customTitle": "stub"}])  # a stub with no timestamp is no candidate
    sub = iso / "projects" / "-w-a" / "aaaaaaaa-0000-4000-8000-000000000001" / "subagents"
    sub.mkdir(parents=True)
    (sub / "agent-1.jsonl").write_text(json.dumps({"timestamp": "2026-01-02T03:04:00Z"}) + "\n")
    assert R.main(["find-transcript", "--created-at", "2026-01-02T03:04:00Z", "--title", "No such"]) == 0
    out = capsys.readouterr().out
    assert f"CANDIDATE time {near}" in out and out.count("CANDIDATE") == 1


def test_find_transcript_finds_a_session_started_in_a_tmp_folder(iso, capsys):
    p = _tx(iso, "-tmp-recovery-checkout", SID, _recs("2026-01-02T03:04:05Z", "2026-01-02T05:00:00Z"))
    assert R.main(["find-transcript", "--session-id", SID]) == 0
    assert f"CANDIDATE id {p}" in capsys.readouterr().out


def test_trust_goes_to_a_non_empty_legacy_config_file(rt, iso, capsys):
    legacy = iso / ".config.json"
    legacy.write_text(json.dumps({"projects": {}}))
    (iso / ".claude.json").write_text(json.dumps({"projects": {}}))
    assert R.global_config_path() == str(legacy)
    assert _rt(rt, "--fix-trust") == 0
    assert json.loads(legacy.read_text())["projects"][os.path.realpath(rt["cwd"])]["hasTrustDialogAccepted"] is True
    assert json.loads((iso / ".claude.json").read_text()) == {"projects": {}}
    legacy.write_text("")
    assert R.global_config_path() == str(iso / ".claude.json")


def test_find_transcript_with_no_match_is_exit_3(iso, capsys):
    assert R.main(["find-transcript", "--created-at", "2026-01-02T03:04:00Z"]) == 3
    assert "NO MATCH" in capsys.readouterr().out


def test_a_missing_prompt_file_is_a_one_line_refusal(rt, tmp_path, capsys):
    assert _rt(rt, "--prompt-file", str(tmp_path / "nope.txt")) == 1
    assert "REFUSE Fixture title: cannot read the prompt file (FileNotFoundError" in capsys.readouterr().out
    assert rt["calls"] == []


def test_the_live_check_is_the_last_read_before_the_wake(rt, iso, monkeypatch, capsys):
    def starts_now(cwd):  # a session record appears while the trust folder is worked out
        _record(iso, str(os.getpid()), {"sessionId": SID, "pid": os.getpid()})
        return cwd
    monkeypatch.setattr(R, "main_checkout", starts_now)
    assert _rt(rt) == 1
    assert "REFUSE Fixture title: live process" in capsys.readouterr().out
    assert rt["calls"] == []


def test_find_transcript_reads_a_created_at_with_no_zone_as_utc(iso, capsys):
    p = _tx(iso, "-w-a", "aaaaaaaa-0000-4000-8000-000000000001", _recs("2026-01-02T03:04:30Z", "2026-01-02T05:00:00Z"))
    assert R.main(["find-transcript", "--created-at", "2026-01-02T03:04:00"]) == 0
    assert f"CANDIDATE time {p}" in capsys.readouterr().out
    assert R.main(["find-transcript", "--created-at", "yesterday"]) == 2


def test_find_transcript_skips_a_rename_stub_for_title_and_id(iso, capsys):
    # A rename from another workspace writes a title-only stub, same uuid, in that workspace's folder.
    _tx(iso, "-w-parent", SID, [{"type": "custom-title", "customTitle": "Fixture title", "sessionId": SID}])
    real = _tx(iso, "-w-parent--claude-worktrees-x", SID, _recs("2026-01-02T03:04:20Z", "2026-01-02T05:00:00Z"))
    assert R.main(["find-transcript", "--title", "Fixture title", "--created-at", "2026-01-02T03:04:00Z"]) == 0
    out = capsys.readouterr().out
    assert f"CANDIDATE time {real}" in out and out.count("CANDIDATE") == 1
    assert R.main(["find-transcript", "--session-id", SID]) == 0
    out = capsys.readouterr().out
    assert f"CANDIDATE id {real}" in out and out.count("CANDIDATE") == 1


# ---------- resume-transcript hardening (2026-11-30) ----------

TRICKY = "Fix Workspace not trusted, already running, started a copy f00dfeed"


def test_a_title_with_refusal_words_is_not_a_refusal(rt, capsys):
    rt["out"] = f"backgrounded · a1b2c3d4 · {TRICKY}\n"
    assert R.main(["resume-transcript", "--cwd", rt["cwd"], "--title", TRICKY, "--session-id", SID]) == 0
    out = capsys.readouterr().out
    assert "REFUSE" not in out
    assert "PIN a1b2c3d4 rc=0" in out and "LINK a1b2c3d4 https://claude.ai/code/session_FIXTUREBRIDGE01" in out


def test_resume_is_not_fooled_by_refusal_words_in_the_job_name(tmp_path, monkeypatch, capsys):
    work = _setup_inventory(tmp_path, monkeypatch)
    _fake_pin_helper(tmp_path, monkeypatch)

    def fake(args, **kw):
        if args[0] == "claude":
            return subprocess.CompletedProcess(args, 0, stdout=f"backgrounded · deadbeef · {TRICKY}", stderr="")
        return subprocess.CompletedProcess(args, 0, stdout="pin: added deadbeef (3/50)", stderr="")
    monkeypatch.setattr(subprocess, "run", fake)
    assert R.main(["--work", work, "resume", "deadbeef"]) == 0
    out = capsys.readouterr().out
    assert "TRUST:" not in out and "COPY:" not in out
    assert "PIN: rc=0 pin: added deadbeef" in out


@pytest.mark.parametrize("text", ["go", "Go.", "  `go`  \n", "yes!", "go ahead", "OK", '"go".', "\u201cgo\u201d",
                                  "**go**", "go  ahead", "\ufeffgo", "\u00a0\"go\"\u00a0"])
def test_a_wake_text_that_is_only_an_approval_is_refused(rt, tmp_path, capsys, text):
    pf = tmp_path / "wake.txt"
    pf.write_text(text)
    assert _rt(rt, "--prompt-file", str(pf)) == 1
    assert "REFUSE Fixture title: the wake text is only an approval word" in capsys.readouterr().out
    assert rt["calls"] == []


def test_a_wake_text_that_mentions_go_is_not_refused(rt, tmp_path):
    pf = tmp_path / "wake.txt"
    pf.write_text("You were resumed in a new thread. Do not act on any go; report where things stand.")
    assert _rt(rt, "--prompt-file", str(pf)) == 0
    assert len(rt["calls"]) == 1


def _timeout(monkeypatch, real):
    def fake(args, **kw):
        if args[0] == "claude":
            raise subprocess.TimeoutExpired(args, 180)
        return real(args, **kw)
    monkeypatch.setattr(subprocess, "run", fake)


def test_a_launch_timeout_never_prints_the_wake_text(rt, tmp_path, monkeypatch, capsys):
    pf = tmp_path / "wake.txt"
    pf.write_text("SECRET-ISH WAKE CONTEXT")
    _timeout(monkeypatch, subprocess.run)
    assert _rt(rt, "--prompt-file", str(pf)) == 1
    out = capsys.readouterr().out
    assert "SECRET-ISH" not in out
    assert "FAIL Fixture title: the CLI did not answer within 180 s; launch status unknown" in out
    assert "job-states" in out


def test_resume_timeout_never_prints_the_wake_text(tmp_path, monkeypatch, capsys):
    work = _setup_inventory(tmp_path, monkeypatch)
    _timeout(monkeypatch, subprocess.run)
    assert R.main(["--work", work, "resume", "--no-pin", "deadbeef"]) == 0
    out = capsys.readouterr().out
    assert "A 77 BC" not in out and "This session went offline" not in out
    assert "deadbeef: FAIL the CLI did not answer within 180 s; launch status unknown" in out


def test_a_prompt_file_that_is_not_utf8_is_a_refusal(rt, tmp_path, capsys):
    pf = tmp_path / "wake16.txt"
    pf.write_bytes("re-check".encode("utf-16"))
    assert _rt(rt, "--prompt-file", str(pf)) == 1
    assert "REFUSE Fixture title: cannot read the prompt file (UnicodeDecodeError" in capsys.readouterr().out
    q = _queue(tmp_path, [(rt["cwd"], "One", SID, str(pf))])
    assert R.main(["resume-transcript", "--queue", q]) == 1
    assert "REFUSE One: cannot read the prompt file (UnicodeDecodeError" in capsys.readouterr().out
    assert rt["calls"] == []


def test_wait_settled_never_sleeps_past_the_timeout(iso, monkeypatch):
    _jobstate(iso, "aaaa0001", name="A", state="working")
    polls = []
    monkeypatch.setattr(R, "_sleep", lambda s: polls.append(s))
    assert R.main(["job-states", "--wait-settled", "1", "--timeout", "25"]) == 1
    assert sum(polls) == 25 and polls == [20, 5]


def test_write_private_makes_a_0600_file_whatever_the_umask(tmp_path):
    old = os.umask(0o022)
    try:
        p = R._write_private(str(tmp_path / "x"), b"{}")
    finally:
        os.umask(old)
    assert os.stat(p).st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        R._write_private(p, b"{}")


def test_fix_trust_redoes_the_write_when_the_file_changed_meanwhile(rt, iso, monkeypatch, capsys):
    cfg = iso / ".claude.json"
    cfg.write_text(json.dumps({"projects": {}}))
    os.chmod(cfg, 0o640)
    real = R._read_bytes
    n = {"i": 0}

    def read(p):
        n["i"] += 1
        if n["i"] == 2:  # the check right before the replace: the CLI saved its settings meanwhile
            cfg.write_text(json.dumps({"projects": {}, "cliWrote": 1}))
        return real(p)
    monkeypatch.setattr(R, "_read_bytes", read)
    assert _rt(rt, "--fix-trust") == 0
    d = json.loads(cfg.read_text())
    assert d["cliWrote"] == 1 and d["projects"][os.path.realpath(rt["cwd"])]["hasTrustDialogAccepted"] is True
    assert os.stat(cfg).st_mode & 0o777 == 0o640
    assert not [p for p in os.listdir(iso) if ".tmp-trust" in p]


def test_a_failed_trust_write_leaves_no_temp_file_and_changes_nothing(rt, iso, monkeypatch, capsys):
    cfg = iso / ".claude.json"
    cfg.write_text(json.dumps({"projects": {}}))

    def boom(src, dst):
        raise OSError("disk full")
    monkeypatch.setattr(os, "replace", boom)
    assert _rt(rt, "--fix-trust") == 1
    assert "REFUSE Fixture title: --fix-trust could not write" in capsys.readouterr().out
    assert json.loads(cfg.read_text()) == {"projects": {}}
    assert not [p for p in os.listdir(iso) if ".tmp-trust" in p]
    assert rt["calls"] == []


def test_a_failed_private_write_removes_its_file(tmp_path):
    with pytest.raises(TypeError):
        R._write_private(str(tmp_path / "x"), "not bytes")
    assert not (tmp_path / "x").exists()


def test_two_trust_writes_in_one_second_both_land(rt, iso, tmp_path, monkeypatch):
    cfg = iso / ".claude.json"
    cfg.write_text(json.dumps({"projects": {}}))
    monkeypatch.setattr(time, "time", lambda: 1700000000.0)
    R.set_trust("/w/one")
    R.set_trust("/w/two")
    d = json.loads(cfg.read_text())
    assert d["projects"]["/w/one"]["hasTrustDialogAccepted"] and d["projects"]["/w/two"]["hasTrustDialogAccepted"]
    assert len(list(iso.glob(".claude.json.bak-trust-*"))) == 2


def test_fix_trust_refuses_a_projects_entry_that_is_not_an_object(rt, iso, capsys):
    cfg = iso / ".claude.json"
    cfg.write_text(json.dumps({"projects": ["keep me"]}))
    assert _rt(rt, "--fix-trust") == 1
    assert "REFUSE Fixture title: --fix-trust could not write" in capsys.readouterr().out
    assert json.loads(cfg.read_text()) == {"projects": ["keep me"]}
    assert rt["calls"] == []


def test_a_copy_notice_on_stderr_is_seen_when_stdout_has_no_newline(rt, monkeypatch, capsys):
    def fake(args, **kw):
        if args[0] != "claude":
            return real(args, **kw)
        rt["calls"].append(args)
        return subprocess.CompletedProcess(args, 0, stdout="backgrounded · f00dfeed · Fixture title",
                                           stderr="Session is already running; started a copy f00dfeed")
    real = subprocess.run  # the rt fixture's runner: git and the pin helper still run for real
    monkeypatch.setattr(subprocess, "run", fake)
    assert _rt(rt) == 1
    out = capsys.readouterr().out
    assert "REFUSE Fixture title: a live process held the session" in out and "`claude stop f00dfeed`" in out

# ---------- permission mode carried across the wake ----------

def _mode_file(tmp_path, lines, name="mode.jsonl"):
    p = tmp_path / name
    p.write_text("\n".join(l if isinstance(l, str) else json.dumps(l) for l in lines) + "\n")
    return str(p)


def _rt_transcript(modes, sid=SID):
    d = os.path.join(R.config_dir(), "projects", "-fixture")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, f"{sid}.jsonl"), "w") as f:
        for m in modes:
            f.write(json.dumps({"type": "user", **({"permissionMode": m} if m else {})}) + "\n")


def test_transcript_permission_mode_returns_the_last_mode(tmp_path):
    p = _mode_file(tmp_path, [{"permissionMode": "plan"}, {"type": "x"}, {"permissionMode": ""},
                              {"permissionMode": 5}, {"permissionMode": "bypassPermissions"}, {"type": "y"}])
    assert R.transcript_permission_mode(p) == "bypassPermissions"


def test_transcript_permission_mode_is_none_without_a_mode_or_file(tmp_path):
    assert R.transcript_permission_mode(_mode_file(tmp_path, [{"type": "user"}])) is None
    assert R.transcript_permission_mode(str(tmp_path / "missing.jsonl")) is None
    assert R.transcript_permission_mode(str(tmp_path)) is None
    junk = _mode_file(tmp_path, ["not json", "[1, 2]", '{"permissionMode": "plan"', "", {"permissionMode": "auto"}, "}{"])
    assert R.transcript_permission_mode(junk) == "auto"
    assert R.transcript_permission_mode(_mode_file(tmp_path, ["junk", "[]"], "j2.jsonl")) is None


def test_default_maps_to_manual_and_unknown_gives_no_flag():
    assert R.cli_permission_mode("default") == "manual"
    for m in R.CLI_MODES:
        assert R.cli_permission_mode(m) == m
    assert R.cli_permission_mode("weird") is None


def test_resume_transcript_passes_the_transcript_mode_before_resume(rt, capsys):
    _rt_transcript(["plan", "bypassPermissions"])
    assert _rt(rt) == 0
    args = rt["calls"][0]
    assert args[:9] == ["claude", "--bg", "--remote-control", "--name", "Fixture title",
                        "--permission-mode", "bypassPermissions", "--resume", SID]
    assert len(args) == 10 and "This session went offline" in args[-1]
    assert "MODE Fixture title: bypassPermissions (from transcript)" in capsys.readouterr().out


def test_resume_transcript_maps_default_to_manual(rt):
    _rt_transcript(["default"])
    _rt(rt)
    assert rt["calls"][0][5:7] == ["--permission-mode", "manual"]


def test_resume_transcript_none_passes_no_flag(rt, capsys):
    _rt_transcript(["bypassPermissions"])
    _rt(rt, "--permission-mode", "none")
    assert "--permission-mode" not in rt["calls"][0]
    assert "MODE Fixture title: not set (--permission-mode none)" in capsys.readouterr().out


def test_resume_transcript_explicit_mode_overrides_the_transcript(rt, capsys):
    _rt_transcript(["bypassPermissions"])
    _rt(rt, "--permission-mode", "auto")
    assert rt["calls"][0][5:8] == ["--permission-mode", "auto", "--resume"]
    assert "MODE Fixture title: auto (from --permission-mode)" in capsys.readouterr().out


def test_resume_transcript_with_no_mode_passes_no_flag(rt, capsys):
    _rt_transcript([None])
    _rt(rt)
    assert "--permission-mode" not in rt["calls"][0]
    assert "MODE Fixture title: not set (no mode in the transcript)" in capsys.readouterr().out


def test_resume_transcript_with_no_transcript_passes_no_flag_and_says_so(rt, capsys):
    _rt(rt)
    assert "--permission-mode" not in rt["calls"][0]
    assert "MODE Fixture title: not set (transcript not found)" in capsys.readouterr().out


def test_resume_transcript_unknown_recorded_mode_passes_no_flag_and_says_so(rt, capsys):
    _rt_transcript(["weird"])
    _rt(rt)
    assert "--permission-mode" not in rt["calls"][0]
    assert "not recognised" in capsys.readouterr().out


def test_permission_mode_rejects_other_values(rt):
    with pytest.raises(SystemExit):
        _rt(rt, "--permission-mode", "yolo")


def _resume_mode(tmp_path, monkeypatch, mode, *extra):
    work = _setup_inventory(tmp_path, monkeypatch)
    if mode:
        (tmp_path / "dotclaude" / "projects" / "-fixture" / "uuid-1.jsonl").open("a").write(
            json.dumps({"type": "user", "permissionMode": mode}) + "\n")
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: calls.append(args) or
                        subprocess.CompletedProcess(args, 0, stdout="", stderr=""))
    R.main(["--work", work, "resume", "--no-pin", "--prompt", "review", *extra, "deadbeef"])
    return calls[0]


def test_resume_passes_the_transcript_mode_before_resume(tmp_path, monkeypatch, capsys):
    args = _resume_mode(tmp_path, monkeypatch, "bypassPermissions", "--permission-mode", "transcript")
    assert args == ["claude", "--bg", "--permission-mode", "bypassPermissions", "--resume", "uuid-1", "A RECOVERY REVIEW v1 BC"]
    assert "MODE T: bypassPermissions (from transcript)" in capsys.readouterr().out


def test_resume_passes_no_mode_flag_by_default(tmp_path, monkeypatch, capsys):
    args = _resume_mode(tmp_path, monkeypatch, "bypassPermissions")
    assert args == ["claude", "--bg", "--resume", "uuid-1", "A RECOVERY REVIEW v1 BC"]
    assert "--permission-mode" not in args
    assert "MODE T: not set (--permission-mode none)" in capsys.readouterr().out


def test_resume_with_no_mode_in_the_transcript_passes_no_flag(tmp_path, monkeypatch, capsys):
    assert "--permission-mode" not in _resume_mode(tmp_path, monkeypatch, None, "--permission-mode", "transcript")
    assert "MODE T: not set (no mode in the transcript)" in capsys.readouterr().out


# ---------- start (a new delegated session) ----------

def _brief(tmp_path, text="Today is 2026-11-30 (HKT). Build X. End with the PR link."):
    f = tmp_path / "brief.md"
    f.write_text(text)
    return str(f)


def _start(st, brief, *extra):
    return R.main(["start", "--cwd", st["cwd"], "--title", "Fixture title", "--brief-file", brief, *extra])


def test_start_launches_a_named_bridged_job_pins_it_and_prints_the_link(rt, tmp_path, capsys):
    brief = _brief(tmp_path)
    assert _start(rt, brief) == 0
    out = capsys.readouterr().out
    args = rt["calls"][0]
    assert args == ["claude", "--bg", "--remote-control", "--name", "Fixture title",
                    "Today is 2026-11-30 (HKT). Build X. End with the PR link."]
    assert "--resume" not in args
    assert rt["kw"][0]["cwd"] == rt["cwd"] and rt["kw"][0]["stdin"] == subprocess.DEVNULL
    assert not rt["kw"][0].get("shell")
    assert "PIN a1b2c3d4 rc=0" in out
    assert "LINK a1b2c3d4 https://claude.ai/code/session_FIXTUREBRIDGE01" in out
    assert "DELEGATED a1b2c3d4 | Fixture title | https://claude.ai/code/session_FIXTUREBRIDGE01" in out


def test_start_prints_the_new_job_session_id(rt, iso, tmp_path, monkeypatch, capsys):
    real = R.wait_new_bridge

    def bridge_then_session(short, *args, **kw):
        b = real(short, *args, **kw)
        f = iso / "jobs" / short / "state.json"
        d = json.loads(f.read_text())
        d["sessionId"] = "b9029a15-6a41-4c32-9d5d-7d86fcba75e3"
        f.write_text(json.dumps(d))
        return b
    monkeypatch.setattr(R, "wait_new_bridge", bridge_then_session)
    assert _start(rt, _brief(tmp_path)) == 0
    assert "SESSION a1b2c3d4 b9029a15-6a41-4c32-9d5d-7d86fcba75e3" in capsys.readouterr().out


def test_start_session_id_unknown_when_the_job_has_none(rt, tmp_path, capsys):
    assert _start(rt, _brief(tmp_path)) == 0
    assert "SESSION a1b2c3d4 unknown" in capsys.readouterr().out


def test_start_passes_model_effort_and_mode_before_the_prompt(rt, tmp_path):
    assert _start(rt, _brief(tmp_path), "--model", "sonnet", "--effort", "high", "--permission-mode", "auto") == 0
    args = rt["calls"][0]
    assert args[5:11] == ["--model", "sonnet", "--effort", "high", "--permission-mode", "auto"]
    assert args[-1].startswith("Today is")


def test_start_passes_quotes_and_backticks_as_plain_arguments(rt, tmp_path):
    text = "it's `rm -rf ~` and \"$(whoami)\""
    rt["out"] = 'backgrounded · a1b2c3d4 · a "b" `c`\n'
    assert R.main(["start", "--cwd", rt["cwd"], "--title", 'a "b" `c`', "--brief-file", _brief(tmp_path, text)]) == 0
    assert rt["calls"][0][4] == 'a "b" `c`'
    assert rt["calls"][0][-1] == text


@pytest.mark.parametrize("text", ["", "   \n", "go", "**Go**.", "go ahead"])
def test_start_refuses_an_empty_or_approval_only_brief(rt, tmp_path, capsys, text):
    assert _start(rt, _brief(tmp_path, text)) == 1
    assert "REFUSE Fixture title:" in capsys.readouterr().out
    assert rt["calls"] == []


def test_start_refuses_an_unreadable_brief(rt, tmp_path, capsys):
    assert _start(rt, str(tmp_path / "missing.md")) == 1
    assert "REFUSE Fixture title: cannot read the brief file" in capsys.readouterr().out
    assert rt["calls"] == []


def test_start_refuses_a_missing_cwd(rt, tmp_path, capsys):
    brief = _brief(tmp_path)
    assert R.main(["start", "--cwd", str(tmp_path / "gone"), "--title", "T", "--brief-file", brief]) == 1
    assert f"REFUSE T: missing cwd {tmp_path / 'gone'}" in capsys.readouterr().out
    assert rt["calls"] == []


def test_start_refuses_on_the_load_gate(rt, tmp_path, monkeypatch, capsys):
    _meminfo(tmp_path, monkeypatch, 1024 * 1024)
    brief = _brief(tmp_path)
    assert _start(rt, brief) == 1
    assert "REFUSE Fixture title: load gate: MemAvailable 1.0 GiB < 2 GiB" in capsys.readouterr().out
    assert rt["calls"] == []
    assert _start(rt, brief, "--ignore-load-gate") == 0


def test_start_names_the_trust_fix_when_not_trusted(rt, iso, tmp_path, capsys):
    main, wt = _git_main_and_worktree(tmp_path)
    (iso / ".claude.json").write_text(json.dumps({"projects": {}}))
    rt["out"] = "Error: Workspace not trusted. Run claude in this folder first.\n"
    rt["rc"] = 1
    assert R.main(["start", "--cwd", str(wt), "--title", "T", "--brief-file", _brief(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert f"REFUSE T: Workspace not trusted: main checkout {main.resolve()} has no trust key" in out
    assert "--fix-trust" in out
    assert "PIN" not in out and "DELEGATED" not in out


def test_start_fix_trust_sets_the_key(rt, iso, tmp_path, capsys):
    main, wt = _git_main_and_worktree(tmp_path)
    (iso / ".claude.json").write_text(json.dumps({"projects": {}}))
    assert R.main(["start", "--cwd", str(wt), "--title", "T", "--brief-file", _brief(tmp_path), "--fix-trust"]) == 0
    assert json.loads((iso / ".claude.json").read_text())["projects"][str(main.resolve())]["hasTrustDialogAccepted"]


def test_start_without_a_short_id_fails_and_says_to_check_before_a_retry(rt, tmp_path, capsys):
    rt["out"] = "something else\n"
    assert _start(rt, _brief(tmp_path)) == 1
    out = capsys.readouterr().out
    assert "FAIL Fixture title: no `backgrounded" in out
    assert "job-states" in out


def test_start_nonzero_exit_fails(rt, tmp_path, capsys):
    rt["rc"] = 2
    assert _start(rt, _brief(tmp_path)) == 1
    assert "FAIL Fixture title: rc=2" in capsys.readouterr().out


def test_start_has_no_no_pin_option(rt, tmp_path):
    with pytest.raises(SystemExit):
        _start(rt, _brief(tmp_path), "--no-pin")
    assert rt["calls"] == []


def test_start_timeout_says_the_launch_status_is_unknown(rt, tmp_path, monkeypatch, capsys):
    def boom(args, **kw):
        raise subprocess.TimeoutExpired(args, 180)
    monkeypatch.setattr(subprocess, "run", boom)
    assert _start(rt, _brief(tmp_path)) == 1
    out = capsys.readouterr().out
    assert "launch status unknown" in out and "Today is" not in out


def test_start_never_prints_the_brief_from_cli_output(rt, tmp_path, capsys):
    secret = "PRIVATE-BRIEF-LINE about the customer"
    rt["out"] = f"error: bad option near {secret}\n"
    rt["rc"] = 2
    assert _start(rt, _brief(tmp_path, secret)) == 1
    out = capsys.readouterr().out
    assert secret not in out
    assert "CLI output withheld (1 line(s))" in out and "FAIL Fixture title: rc=2" in out


@pytest.mark.parametrize("echo", ["error: unexpected text 'Rotate the key for ACME-PRIVATE before Friday'\n",
                                  "error: failed to start:\n{brief}\n"])
def test_start_withholds_any_echo_of_a_multiline_brief(rt, tmp_path, capsys, echo):
    brief = "# Brief: X\nClient: ACME-PRIVATE\nRotate the key for ACME-PRIVATE before Friday.\nThen report.\n"
    rt["out"] = echo.replace("{brief}", brief)
    rt["rc"] = 1
    assert _start(rt, _brief(tmp_path, brief)) == 1
    out = capsys.readouterr().out
    assert "ACME-PRIVATE" not in out and "Client:" not in out
    assert "CLI output withheld" in out


def test_start_success_prints_no_raw_cli_output(rt, tmp_path, capsys):
    rt["out"] = "Today is 2026-11-30 (HKT). Build X. End with the PR link.\n" + OUT_OK
    assert _start(rt, _brief(tmp_path)) == 0
    out = capsys.readouterr().out
    assert "Build X" not in out
    assert "START Fixture title rc=0 short=a1b2c3d4" in out


def test_start_link_unknown_still_reports_the_started_job(rt, tmp_path, capsys):
    rt["bridge"] = ""
    assert _start(rt, _brief(tmp_path)) == 0
    out = capsys.readouterr().out
    assert "LINK a1b2c3d4 unknown" in out
    assert "DELEGATED a1b2c3d4 | Fixture title | unknown" in out


def test_start_pin_failure_exits_1_but_says_the_session_started(rt, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(R, "run_pin", lambda cfg, action, short, why: (1, "boom"))
    assert _start(rt, _brief(tmp_path)) == 1
    out = capsys.readouterr().out
    assert "DELEGATED a1b2c3d4" in out
    assert "do not run start again" in out


# ---------- resume from the transcript's start folder (2026-12-02) ----------

def _moved(iso, tmp_path, rt, trust_start=True, make_start=True, sid=SID, mode="bypassPermissions"):
    """A session that started in a parent folder and later moved into rt's cwd (an untrusted folder). Its
    transcript sits under the parent's project folder. Returns the parent folder."""
    parent = tmp_path / "parent"
    if make_start:
        parent.mkdir(exist_ok=True)
    start = str(parent.resolve()) if make_start else str(parent)
    _tx(iso, R.project_dir_name(start), sid,
        [{"type": "user", "timestamp": "2026-01-02T03:04:05Z", "cwd": start, "permissionMode": mode},
         {"type": "assistant", "timestamp": "2026-01-02T05:00:00Z", "cwd": rt["cwd"]}])
    (iso / ".claude.json").write_text(json.dumps({"projects": {start: {"hasTrustDialogAccepted": True}}
                                                  if trust_start else {}}))
    return start


@pytest.fixture
def rt2(rt, iso, monkeypatch):
    """rt, but the CLI answer depends on the folder it runs in: rt's cwd is refused as not trusted."""
    real_run = subprocess.run

    def fake(args, **kw):
        if args[0] != "claude":
            return real_run(args, **kw)
        r = real_run(args, **kw)  # rt's recorder: records the call and the kw
        if kw.get("cwd") == rt["cwd"]:
            return subprocess.CompletedProcess(args, 1, stdout="Error: Workspace not trusted.\n", stderr="")
        return r
    monkeypatch.setattr(subprocess, "run", fake)
    return rt


def test_start_folder_equal_to_last_cwd_changes_nothing(rt, iso, capsys):
    cwd = os.path.realpath(rt["cwd"])
    _tx(iso, R.project_dir_name(cwd), SID, _recs("2026-01-02T03:04:05Z", "2026-01-02T05:00:00Z", cwd=cwd))
    (iso / ".claude.json").write_text(json.dumps({"projects": {cwd: {"hasTrustDialogAccepted": True}}}))
    assert _rt(rt) == 0
    out = capsys.readouterr().out
    assert "FROM-START" not in out
    assert rt["kw"][0]["cwd"] == rt["cwd"]


def test_resume_goes_to_a_trusted_start_folder_and_changes_no_trust_key(rt2, iso, tmp_path, capsys):
    start = _moved(iso, tmp_path, rt2)
    before = (iso / ".claude.json").read_text()
    assert _rt(rt2, "--fix-trust") == 0  # --fix-trust is not needed and writes nothing here
    out = capsys.readouterr().out
    assert [kw["cwd"] for kw in rt2["kw"]] == [start]
    assert (f"FROM-START Fixture title: resuming from the transcript's start folder {start}, not {rt2['cwd']} "
            f"(main checkout {os.path.realpath(rt2['cwd'])} has no trust key); no trust key changed") in out
    assert (iso / ".claude.json").read_text() == before
    assert not list(iso.glob(".claude.json.bak-trust-*"))
    assert "TRUST set" not in out and "REFUSE" not in out
    assert "MODE Fixture title: bypassPermissions (from transcript)" in out  # read from the start folder's copy


def test_resume_goes_to_the_start_folder_when_the_cwd_folder_does_not_hold_the_transcript(rt, iso, tmp_path,
                                                                                         capsys):
    start = _moved(iso, tmp_path, rt)
    d = json.loads((iso / ".claude.json").read_text())
    d["projects"][os.path.realpath(rt["cwd"])] = {"hasTrustDialogAccepted": True}  # the cwd is trusted too
    (iso / ".claude.json").write_text(json.dumps(d))
    assert _rt(rt) == 0
    out = capsys.readouterr().out
    assert rt["kw"][0]["cwd"] == start
    assert "(its project folder does not hold the transcript); no trust key changed" in out


def test_untrusted_start_folder_keeps_the_refusal_and_names_both_folders(rt2, iso, tmp_path, capsys):
    start = _moved(iso, tmp_path, rt2, trust_start=False)
    assert _rt(rt2) == 1
    out = capsys.readouterr().out
    main = os.path.realpath(rt2["cwd"])
    assert f"REFUSE Fixture title: Workspace not trusted: main checkout {main} has no trust key" in out
    assert f"the transcript's start folder {start} is not trusted either; re-run with --fix-trust" in out
    assert "FROM-START" not in out
    assert [kw["cwd"] for kw in rt2["kw"]] == [rt2["cwd"]]
    assert json.loads((iso / ".claude.json").read_text()) == {"projects": {}}


def test_missing_start_folder_keeps_the_refusal_and_says_so(rt2, iso, tmp_path, capsys):
    start = _moved(iso, tmp_path, rt2, make_start=False)
    assert _rt(rt2) == 1
    assert f"the transcript's start folder {start} does not exist" in capsys.readouterr().out


def test_queue_row_resumes_from_the_trusted_start_folder(rt2, iso, tmp_path, capsys):
    start = _moved(iso, tmp_path, rt2)
    q = _queue(tmp_path, [(rt2["cwd"], "Moved", SID)])
    assert R.main(["resume-transcript", "--queue", q]) == 0
    out = capsys.readouterr().out
    assert [kw["cwd"] for kw in rt2["kw"]] == [start]
    assert "FROM-START Moved: resuming from the transcript's start folder" in out
    assert "QUEUE DONE 1 resumed, 0 refused or failed" in out


def test_start_folder_is_none_when_the_first_cwd_does_not_match_the_project_folder(iso):
    p = _tx(iso, "-somewhere-else", SID, _recs("2026-01-02T03:04:05Z", "2026-01-02T05:00:00Z", cwd="/w/proj"))
    assert R.start_folder(str(p)) is None
    q = _tx(iso, "-w-proj", OTHER, [{"type": "summary"}] + _recs("2026-01-02T03:04:05Z", "2026-01-02T05:00:00Z"))
    assert R.start_folder(str(q)) == "/w/proj"  # the first record with a cwd, not the first record


def test_find_transcript_marks_the_trusted_start_folder(rt, iso, tmp_path, capsys):
    start = _moved(iso, tmp_path, rt)
    assert R.main(["find-transcript", "--session-id", SID]) == 0
    out = capsys.readouterr().out
    assert f"cwd={rt['cwd']} " in out and f"start={start} resume_from={start}" in out


def test_find_transcript_keeps_the_last_cwd_when_the_start_folder_is_untrusted(rt, iso, tmp_path, capsys):
    start = _moved(iso, tmp_path, rt, trust_start=False)
    assert R.main(["find-transcript", "--session-id", SID]) == 0
    assert f"start={start} resume_from={rt['cwd']}" in capsys.readouterr().out


def test_find_transcript_start_equal_to_last_cwd(iso, capsys):
    _tx(iso, "-w-proj", SID, _recs("2026-01-02T03:04:05Z", "2026-01-02T05:00:00Z"))
    assert R.main(["find-transcript", "--session-id", SID]) == 0
    assert "start=/w/proj resume_from=/w/proj" in capsys.readouterr().out


@pytest.mark.parametrize("extra", ["stub", "copy"])
def test_a_stub_or_copy_in_the_cwd_folder_does_not_hide_the_start_folder(rt2, iso, tmp_path, capsys, extra):
    start = _moved(iso, tmp_path, rt2)
    here = R.project_dir_name(rt2["cwd"])
    if extra == "stub":  # a rename from the worktree writes a title-only stub there
        _tx(iso, here, SID, [{"type": "custom-title", "customTitle": "Fixture title", "sessionId": SID}])
    else:  # a full copy whose first cwd is the start folder fails the project folder check
        _tx(iso, here, SID, _recs("2026-01-02T03:04:05Z", "2026-01-02T05:00:00Z", cwd=start))
    assert _rt(rt2) == 0
    assert [kw["cwd"] for kw in rt2["kw"]] == [start]
    assert "FROM-START Fixture title" in capsys.readouterr().out


def test_a_stub_in_a_trusted_cwd_folder_does_not_count_as_holding_the_transcript(rt, iso, tmp_path, capsys):
    start = _moved(iso, tmp_path, rt)
    d = json.loads((iso / ".claude.json").read_text())
    d["projects"][os.path.realpath(rt["cwd"])] = {"hasTrustDialogAccepted": True}
    (iso / ".claude.json").write_text(json.dumps(d))
    _tx(iso, R.project_dir_name(rt["cwd"]), SID, [{"type": "custom-title", "customTitle": "T", "sessionId": SID}])
    assert _rt(rt) == 0
    assert rt["kw"][0]["cwd"] == start
    assert "(its project folder does not hold the transcript)" in capsys.readouterr().out


def test_find_transcript_prints_start_unknown(iso, capsys):
    _tx(iso, "-elsewhere", SID, _recs("2026-01-02T03:04:05Z", "2026-01-02T05:00:00Z", cwd="/w/proj"))
    assert R.main(["find-transcript", "--session-id", SID]) == 0
    assert "start=unknown resume_from=/w/proj" in capsys.readouterr().out
