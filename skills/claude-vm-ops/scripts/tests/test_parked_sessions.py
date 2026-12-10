"""Tests for parked_sessions.py, on a fake /proc tree and a fake home folder."""
import importlib.util
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "parked_sessions.py"
SECRET = "sk-" + "ant-oat01-FAKEVALUE123"  # split so no secret scanner mistakes the fixture for a key
NOW = 1_800_000_000.0  # fixed clock for quiet_h
HEADER = "Num       RefCount Protocol Flags    Type St Inode Path\n"
as_root = pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                             reason="root reads a mode 000 path, so the failure cannot be made")


def load():
    spec = importlib.util.spec_from_file_location("parked_sessions", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def iso(hours_ago):
    return datetime.fromtimestamp(NOW - hours_ago * 3600, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def add_proc(proc, pid, args, ppid=1, rss_kb=102400):
    d = proc / str(pid)
    d.mkdir(parents=True)
    (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in args) + b"\0")
    (d / "status").write_text(f"Name:\tclaude\nPPid:\t{ppid}\nVmRSS:\t{rss_kb} kB\n")


def add_session(home, pid, sid, name=None, msg_hours=None):
    data = {"sessionId": sid, "status": "idle", "cwd": "/w"}
    if name:
        data["name"] = name
    (home / ".claude" / "sessions" / f"{pid}.json").write_text(json.dumps(data))
    if msg_hours is not None:
        (home / ".claude" / "projects" / "-p" / f"{sid}.jsonl").write_text(
            json.dumps({"type": "user", "timestamp": iso(msg_hours)}) + "\n")


@pytest.fixture
def box(tmp_path):
    proc, home = tmp_path / "proc", tmp_path / "home"
    (proc / "net").mkdir(parents=True)
    (proc / "net" / "unix").write_text(HEADER)
    (home / ".claude" / "sessions").mkdir(parents=True)
    (home / ".claude" / "projects" / "-p").mkdir(parents=True)
    return proc, home


def lookup(home):
    return lambda uid: ("acct", str(home))


SPARE = ["claude", "bg-spare", "--bg-spare"]


def test_classifies_session_parent_spare_and_unknown(box):
    ps = load()
    proc, home = box
    add_proc(proc, 100, SPARE + ["/run/w.claim.sock"])              # parent of 101
    add_proc(proc, 101, SPARE + ["/run/a.claim.sock"], ppid=100)
    add_proc(proc, 102, SPARE + ["/run/b.claim.sock"])
    add_proc(proc, 103, SPARE + ["/run/c.claim.sock"])
    add_proc(proc, 104, ["claude", "--sdk-url", "x"])               # not bg-spare
    add_proc(proc, 105, ["pgrep", "-f", "--", "--bg-spare"])        # not claude
    # b listens, and also has a connected entry listed after it; c only has a connected entry.
    (proc / "net" / "unix").write_text(
        HEADER + "0000: 00000002 00000000 00010000 0001 01 11 /run/b.claim.sock\n"
                 "0000: 00000003 00000000 00000000 0001 03 13 /run/b.claim.sock\n"
                 "0000: 00000002 00000000 00000000 0001 01 12 /run/c.claim.sock\n")
    add_session(home, 101, "s1", name="Fix login")
    (home / ".claude" / "projects" / "-p" / "s1.jsonl").write_text(
        json.dumps({"type": "user", "timestamp": iso(50)}) + "\n"
        + json.dumps({"type": "assistant", "timestamp": iso(48)}) + "\n"
        + json.dumps({"type": "system", "timestamp": iso(1)}) + "\n")
    rows, ok = ps.scan(str(proc), lookup(home), now=NOW)
    assert ok
    by = {r["pid"]: r for r in rows}
    assert set(by) == {100, 101, 102, 103}
    assert by[101]["kind"] == "session" and by[101]["name"] == "Fix login"
    assert by[101]["quiet_h"] == 48.0  # the system entry after it does not count
    assert by[100]["kind"] == "parent"
    assert by[102]["kind"] == "spare"  # a later connected entry does not hide the listener
    assert by[103]["kind"] == "unknown"
    assert by[101]["rss_mb"] == 100 and by[101]["ppid"] == 100
    assert rows[0]["pid"] == 101  # longest quiet first; rows with no time sort last
    assert all(not r["unreadable"] for r in rows)


def test_latest_copy_wins_across_project_folders(box):
    ps = load()
    proc, home = box
    add_proc(proc, 201, SPARE + ["/s"])
    add_session(home, 201, "s2", msg_hours=90)
    other = home / ".claude" / "projects" / "-q"
    other.mkdir()
    big = json.dumps({"type": "assistant", "timestamp": iso(10), "pad": "x" * 70000}) + "\n"
    (other / "s2.jsonl").write_text(big + json.dumps({"type": "user", "timestamp": iso(5)}) + "\n")
    rows, _ = ps.scan(str(proc), lookup(home), now=NOW)
    assert rows[0]["quiet_h"] == 5.0 and not rows[0]["unreadable"]


def test_a_copy_with_no_message_time_is_marked_even_when_another_copy_has_one(box):
    ps = load()
    proc, home = box
    add_proc(proc, 202, SPARE + ["/s"])
    add_session(home, 202, "s7", msg_hours=90)
    other = home / ".claude" / "projects" / "-q"
    other.mkdir()
    # One entry bigger than the tail: no complete message can be read from this copy.
    (other / "s7.jsonl").write_text(json.dumps({"type": "user", "timestamp": iso(1), "pad": "x" * 70000}) + "\n")
    rows, _ = ps.scan(str(proc), lookup(home), now=NOW)
    assert rows[0]["quiet_h"] == 90.0 and rows[0]["unreadable"] == ["no message time"]


def test_tail_keeps_a_whole_first_line_and_drops_a_cut_one(tmp_path):
    ps = load()
    whole = json.dumps({"type": "user", "timestamp": "T-WHOLE"}).encode() + b"\n"
    meta = json.dumps({"type": "system"}).encode() + b"\n"
    f = tmp_path / "t.jsonl"
    f.write_bytes(b"x" * 9 + b"\n" + whole + meta)
    # The tail starts exactly at the whole user line: it must be kept.
    assert ps.last_message_ts(str(f), tail_bytes=len(whole) + len(meta)) == "T-WHOLE"
    # The tail starts inside the user line: the cut line is dropped, nothing else qualifies.
    assert ps.last_message_ts(str(f), tail_bytes=len(whole) + len(meta) - 5) is None
    # Control: with the whole file read, the line is found.
    assert ps.last_message_ts(str(f)) == "T-WHOLE"


def test_tail_read_is_bounded(tmp_path, monkeypatch):
    ps = load()
    f = tmp_path / "t.jsonl"
    f.write_bytes(b"a" * 5000 + b"\n" + json.dumps({"type": "user", "timestamp": "T"}).encode() + b"\n")
    sizes = []
    real_open = open

    class Spy:
        def __init__(self, fh):
            self.fh = fh

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.fh.close()

        def seek(self, *a):
            return self.fh.seek(*a)

        def read(self, n=-1):
            sizes.append(n)
            return self.fh.read(n)

    monkeypatch.setattr("builtins.open", lambda p, m="r", *a, **k: Spy(real_open(p, m, *a, **k)))
    assert ps.last_message_ts(str(f), tail_bytes=100) == "T"
    assert sizes == [101]


def test_unreadable_net_unix_and_bad_session_file_fail_closed(box):
    ps = load()
    proc, home = box
    (proc / "net" / "unix").unlink()
    add_proc(proc, 301, SPARE + ["/s"])
    (home / ".claude" / "sessions" / "301.json").write_text("{not json")
    rows, ok = ps.scan(str(proc), lookup(home), now=NOW)
    assert not ok
    assert rows[0]["unreadable"] == ["/proc/net/unix", "session file"]
    assert rows[0]["kind"] == "unknown"


@as_root
def test_session_file_permission_error_is_marked(box):
    ps = load()
    proc, home = box
    add_proc(proc, 302, SPARE + ["/s"])
    sess = home / ".claude" / "sessions" / "302.json"
    sess.write_text(json.dumps({"sessionId": "x"}))
    sess.chmod(0)
    try:
        rows, _ = ps.scan(str(proc), lookup(home), now=NOW)
    finally:
        sess.chmod(0o600)
    assert rows[0]["unreadable"] == ["session file"]


@as_root
def test_projects_folder_permission_error_is_marked(box):
    ps = load()
    proc, home = box
    add_proc(proc, 303, SPARE + ["/s"])
    add_session(home, 303, "s3", msg_hours=2)
    projects = home / ".claude" / "projects"
    projects.chmod(0)
    try:
        rows, _ = ps.scan(str(proc), lookup(home), now=NOW)
    finally:
        projects.chmod(0o700)
    assert "projects folder" in rows[0]["unreadable"] and rows[0]["quiet_h"] is None
    rows, _ = ps.scan(str(proc), lookup(home), now=NOW)  # control: readable again
    assert rows[0]["quiet_h"] == 2.0 and not rows[0]["unreadable"]


def test_session_with_no_message_time_is_marked(box):
    ps = load()
    proc, home = box
    add_proc(proc, 304, SPARE + ["/s"])
    add_session(home, 304, "s4")  # no transcript at all
    rows, _ = ps.scan(str(proc), lookup(home), now=NOW)
    assert rows[0]["unreadable"] == ["no message time"]


def test_process_that_cannot_be_read_is_marked_not_dropped(box):
    ps = load()
    proc, home = box
    add_proc(proc, 305, SPARE + ["/s"])
    (proc / "305" / "status").unlink()  # the folder is still there, so it did not exit
    rows, _ = ps.scan(str(proc), lookup(home), now=NOW)
    assert [r["pid"] for r in rows] == [305] and rows[0]["unreadable"] == ["process"]


def test_main_exit_codes_use_the_patched_lookup(box, monkeypatch, capsys):
    ps = load()
    proc, home = box
    calls = []
    monkeypatch.setattr(ps, "home_of", lambda uid: calls.append(uid) or ("acct", str(home)))
    add_proc(proc, 401, SPARE + ["/s"])
    assert ps.main(["--proc-root", str(proc)]) == 0  # all readable
    out, err = capsys.readouterr()
    assert calls and json.loads(out.splitlines()[0])["pid"] == 401 and "total=1" in err
    (proc / "net" / "unix").unlink()
    assert ps.main(["--proc-root", str(proc)]) == 3
    assert "net_unix=UNREADABLE" in capsys.readouterr().err
    (proc / "401" / "cmdline").unlink()
    (proc / "401" / "status").unlink()
    (proc / "401").rmdir()
    assert ps.main(["--proc-root", str(proc)]) == 3  # no rows, but the socket table failed
    assert ps.main(["--proc-root", str(proc / "missing")]) == 2
    assert "cannot list" in capsys.readouterr().err


def test_name_is_redacted(box):
    ps = load()
    proc, home = box
    add_proc(proc, 501, SPARE + ["/s"])
    add_session(home, 501, "s5", name="Rotate " + SECRET, msg_hours=1)
    rows, _ = ps.scan(str(proc), lookup(home), now=NOW)
    assert rows[0]["name"] == "Rotate [REDACTED]"
    assert ps.redact("Fix the login page") == "Fix the login page"  # control: normal text kept


def test_last_message_ts_none_and_bad_time(tmp_path):
    ps = load()
    f = tmp_path / "t.jsonl"
    f.write_text(json.dumps({"type": "system", "timestamp": "x"}) + "\nnot json\n")
    assert ps.last_message_ts(str(f)) is None
    assert ps.hours_since("not a time", NOW) is None
    assert ps.hours_since(iso(2), NOW) == 2.0


def test_bg_spare_socket():
    ps = load()
    assert ps.bg_spare_socket(["/usr/bin/claude", "--bg-spare", "/a"]) == "/a"
    assert ps.bg_spare_socket(["claude.exe", "--bg-spare"]) == ""
    assert ps.bg_spare_socket(["claude", "daemon"]) is None
    assert ps.bg_spare_socket(["grep", "--bg-spare"]) is None
    assert ps.bg_spare_socket([]) is None


def test_help_from_the_command_line():
    r = subprocess.run([sys.executable, "-I", str(SCRIPT), "--help"], capture_output=True, text=True,
                       timeout=30)
    assert r.returncode == 0 and "usage:" in r.stdout and "private path" in r.stdout
    bad = subprocess.run([sys.executable, "-I", str(SCRIPT), "--bogus"], capture_output=True, text=True,
                         timeout=30)
    assert bad.returncode == 2


def test_never_opens_a_file_for_writing(box, monkeypatch):
    ps = load()
    proc, home = box
    add_proc(proc, 601, SPARE + ["/s"])
    add_session(home, 601, "s6", msg_hours=3)
    opened = []
    real_open = open

    def guard(path, mode="r", *a, **k):
        assert not any(c in mode for c in "wax+"), f"write open of {path}"
        opened.append(os.path.basename(str(path)))
        return real_open(path, mode, *a, **k)

    monkeypatch.setattr("builtins.open", guard)
    rows, _ = ps.scan(str(proc), lookup(home), now=NOW)
    assert rows[0]["quiet_h"] == 3.0
    # Every open site ran under the guard: socket table, process files, session file, transcript.
    assert {"unix", "cmdline", "status", "601.json", "s6.jsonl"} <= set(opened)


# --- --precheck ---------------------------------------------------------------------------------

def add_turns(home, sid, entries):
    (home / ".claude" / "projects" / "-p" / f"{sid}.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in entries))


def assistant(text, stop="end_turn", hours=2, **extra):
    return dict(type="assistant", timestamp=iso(hours),
                message=dict(stop_reason=stop, content=[{"type": "text", "text": text}]), **extra)


def fake_git(answers):
    """A git_runner that answers by sub-command and records the uid it was asked to run as."""
    seen = []

    def run(uid, gid, home, cwd, *args):
        seen.append((uid, gid, cwd, args[0]))
        return answers[args[0]]
    return run, seen


CLEAN = {"rev-parse": (0, "true", ""), "status": (0, "", ""), "rev-list": (0, "0", "")}
NOT_REPO = (128, "", "fatal: not a git repository (or any of the parent directories): .git")


def precheck(ps, proc, home, runner):
    return ps.scan(str(proc), lookup(home), now=NOW, precheck=True, git_runner=runner,
                   gid_lookup=lambda uid: 4242)


def test_precheck_reads_pin_last_turn_tail_and_git(box, tmp_path):
    ps = load()
    proc, home = box
    cwd = tmp_path / "wt"
    cwd.mkdir()
    add_proc(proc, 701, SPARE + ["/s"])
    (home / ".claude" / "sessions" / "701.json").write_text(
        json.dumps({"sessionId": "abcdef12-0000", "status": "idle", "cwd": str(cwd)}))
    add_turns(home, "abcdef12-0000", [
        {"type": "user", "timestamp": iso(3)},
        assistant("Plan ready. Reply   go   to run it. " + SECRET, hours=2),
        assistant("sub-agent noise", stop="tool_use", hours=1, isSidechain=True),
    ])
    (home / ".claude" / "jobs").mkdir()
    (home / ".claude" / "jobs" / "pins.json").write_text(json.dumps(["zz999999", "abcdef12"]))
    runner, seen = fake_git({"rev-parse": (0, "true", ""), "status": (0, " M a.py\n?? b.txt\n?? c.txt", ""),
                             "rev-list": (0, "2", "")})
    rows, _ = precheck(ps, proc, home, runner)
    r = rows[0]
    assert r["pinned"] is True
    assert (r["last_type"], r["last_stop"]) == ("assistant", "end_turn")  # sidechain entry skipped
    assert r["last_tail"] == "Plan ready. Reply go to run it. [REDACTED]"
    assert (r["git"], r["git_dirty"], r["git_untracked"], r["git_unpushed"]) == ("repo", 1, 2, 2)
    assert {(u, g) for u, g, _, _ in seen} == {(os.stat(proc / "701").st_uid, 4242)}  # never root
    assert not r["unreadable"]


def test_precheck_unpinned_mid_turn_and_not_a_repo(box, tmp_path):
    ps = load()
    proc, home = box
    add_proc(proc, 702, SPARE + ["/s"])
    (home / ".claude" / "sessions" / "702.json").write_text(
        json.dumps({"sessionId": "s702", "status": "waiting", "cwd": str(tmp_path)}))
    add_turns(home, "s702", [assistant("", stop="tool_use")])
    runner, _ = fake_git({"rev-parse": NOT_REPO})
    rows, _ = precheck(ps, proc, home, runner)
    r = rows[0]
    assert r["pinned"] is False  # no pins.json at all
    assert r["last_stop"] == "tool_use" and r["last_tail"] == ""
    assert r["git"] == "not a repo" and r["git_unpushed"] is None
    assert not r["unreadable"]


def test_precheck_fails_closed(box, tmp_path):
    ps = load()
    proc, home = box
    add_proc(proc, 703, SPARE + ["/s"])
    (home / ".claude" / "sessions" / "703.json").write_text(
        json.dumps({"sessionId": "s703", "status": "idle", "cwd": str(tmp_path)}))
    add_turns(home, "s703", [{"type": "system", "timestamp": iso(1)}])  # no user or assistant entry
    (home / ".claude" / "jobs").mkdir()
    (home / ".claude" / "jobs" / "pins.json").write_text("{broken")
    runner, _ = fake_git({"rev-parse": (0, "true", ""), "status": (0, "", ""), "rev-list": (0, "oops", "")})
    rows, _ = precheck(ps, proc, home, runner)
    r = rows[0]
    assert r["pinned"] is None and r["git"] is None and r["git_unpushed"] is None
    assert {"pins file", "last entry", "git"} <= set(r["unreadable"])


def test_precheck_missing_cwd_and_git_that_cannot_start(box, tmp_path):
    ps = load()
    proc, home = box
    add_proc(proc, 704, SPARE + ["/s"])
    add_proc(proc, 705, SPARE + ["/t"])
    (home / ".claude" / "sessions" / "704.json").write_text(
        json.dumps({"sessionId": "s704", "status": "idle", "cwd": str(tmp_path / "gone")}))
    (home / ".claude" / "sessions" / "705.json").write_text(
        json.dumps({"sessionId": "s705", "status": "idle", "cwd": str(tmp_path)}))
    add_turns(home, "s704", [assistant("done")])
    add_turns(home, "s705", [assistant("done")])

    def broken(uid, gid, home_, cwd, *args):
        raise PermissionError("cannot switch user")
    rows, _ = precheck(ps, proc, home, broken)
    by = {r["pid"]: r for r in rows}
    assert by[704]["git"] == "cwd missing" and by[704]["unreadable"] == ["cwd missing"]  # git never started
    assert by[705]["git"] is None and by[705]["unreadable"] == ["git"]


def test_without_precheck_rows_have_no_precheck_columns(box):
    ps = load()
    proc, home = box
    add_proc(proc, 706, SPARE + ["/s"])
    add_session(home, 706, "s706", msg_hours=1)
    rows, _ = ps.scan(str(proc), lookup(home), now=NOW)
    assert "pinned" not in rows[0] and "git" not in rows[0]


@pytest.mark.skipif(not (os.path.exists("/usr/bin/git") or os.path.exists("/bin/git")) or os.getuid() == 0,
                    reason="run_git_as uses /usr/bin:/bin, and refuses root")
def test_git_state_on_a_real_repo_as_this_user(tmp_path):
    ps = load()
    repo = tmp_path / "r"
    repo.mkdir()
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "one"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, env=env, capture_output=True)
    (repo / "new.txt").write_text("x")
    subprocess.run(["git", "-C", str(repo), "config", "status.showUntrackedFiles", "no"], check=True)

    def runner(cwd):
        return lambda *args: ps.run_git_as(os.getuid(), os.getgid(), str(tmp_path), cwd, *args)
    st = ps.git_state(str(repo), runner(str(repo)))
    assert st == {"git": "repo", "git_dirty": 0, "git_untracked": 1, "git_unpushed": 1}
    plain = tmp_path / "plain"
    plain.mkdir()
    assert ps.git_state(str(plain), runner(str(plain)))["git"] == "not a repo"  # control


def one_session(ps, box, tmp_path, pid, sid):
    proc, home = box
    add_proc(proc, pid, SPARE + ["/s"])
    (home / ".claude" / "sessions" / f"{pid}.json").write_text(
        json.dumps({"sessionId": sid, "status": "idle", "cwd": str(tmp_path)}))
    add_turns(home, sid, [assistant("done")])
    (home / ".claude" / "jobs").mkdir(exist_ok=True)
    return proc, home


def test_precheck_pin_found_through_the_jobs_state_file(box, tmp_path):
    ps = load()
    proc, home = one_session(ps, box, tmp_path, 801, "9f0e1111-resumed")
    jobs = home / ".claude" / "jobs"
    (jobs / "pins.json").write_text(json.dumps(["ab12cd34"]))
    (jobs / "ab12cd34").mkdir()
    (jobs / "ab12cd34" / "state.json").write_text(json.dumps({"sessionId": "9f0e1111-resumed"}))
    rows, _ = precheck(ps, proc, home, fake_git(CLEAN)[0])
    assert rows[0]["pinned"] is True and not rows[0]["unreadable"]
    (jobs / "ab12cd34" / "state.json").write_text(json.dumps({"sessionId": "other"}))
    rows, _ = precheck(ps, proc, home, fake_git(CLEAN)[0])
    assert rows[0]["pinned"] is False  # control: a different session id is not this one


@pytest.mark.parametrize("bad", ["null", "{}", "[123]", '["../x"]', "{broken"])
def test_precheck_pins_file_of_the_wrong_shape_is_unreadable(box, tmp_path, bad):
    ps = load()
    proc, home = one_session(ps, box, tmp_path, 802, "s802")
    (home / ".claude" / "jobs" / "pins.json").write_text(bad)
    rows, _ = precheck(ps, proc, home, fake_git(CLEAN)[0])
    assert rows[0]["pinned"] is None and rows[0]["unreadable"] == ["pins file"]


@pytest.mark.parametrize("kind", ["link", "broken-link", "fifo"])
def test_precheck_pins_file_that_is_not_a_regular_file_is_unreadable(box, tmp_path, kind):
    ps = load()
    proc, home = one_session(ps, box, tmp_path, 803, "s803")
    pins = home / ".claude" / "jobs" / "pins.json"
    if kind == "link":
        real = tmp_path / "real.json"
        real.write_text(json.dumps(["s803"]))
        pins.symlink_to(real)
    elif kind == "broken-link":
        pins.symlink_to(tmp_path / "gone.json")
    else:
        os.mkfifo(pins)  # a plain open would block here forever
    rows, _ = precheck(ps, proc, home, fake_git(CLEAN)[0])
    assert rows[0]["pinned"] is None and rows[0]["unreadable"] == ["pins file"]


def test_precheck_git_error_other_than_not_a_repo_is_unreadable(box, tmp_path):
    ps = load()
    proc, home = one_session(ps, box, tmp_path, 804, "s804")
    runner, _ = fake_git({"rev-parse": (128, "", "fatal: detected dubious ownership in repository at '/w'")})
    rows, _ = precheck(ps, proc, home, runner)
    assert rows[0]["git"] is None and rows[0]["unreadable"] == ["git"]


def test_precheck_main_exits_3_when_only_a_precheck_column_failed(box, tmp_path, monkeypatch, capsys):
    ps = load()
    proc, home = one_session(ps, box, tmp_path, 805, "s805")
    monkeypatch.setattr(ps, "home_of", lambda uid: ("acct", str(home)))
    monkeypatch.setattr(ps, "run_git_as", lambda *a: NOT_REPO)  # git's real words
    assert ps.main(["--proc-root", str(proc), "--precheck"]) == 0  # control: all checks readable
    (home / ".claude" / "jobs" / "pins.json").write_text("{broken")
    assert ps.main(["--proc-root", str(proc), "--precheck"]) == 3
    capsys.readouterr()


def test_run_git_as_refuses_root_before_starting_git(monkeypatch):
    ps = load()
    started = []
    monkeypatch.setattr(ps.subprocess, "run", lambda *a, **k: started.append(a))
    for uid, gid in ((0, 1000), (1000, 0)):
        with pytest.raises(OSError):
            ps.run_git_as(uid, gid, "/home/x", "/w", "status")
    assert not started


def test_precheck_cut_off_last_line_is_unreadable(box, tmp_path):
    ps = load()
    proc, home = one_session(ps, box, tmp_path, 806, "s806")
    path = home / ".claude" / "projects" / "-p" / "s806.jsonl"
    with open(path, "a") as f:
        f.write('{"type": "assistant", "timestamp": "2026-11-19T00:00:00Z", "message": {"stop_rea')
    rows, _ = precheck(ps, proc, home, fake_git(CLEAN)[0])
    assert "last entry" in rows[0]["unreadable"]  # the older "done" turn is not taken as the last word


def test_precheck_unresolved_pinned_job_is_unknown_not_unpinned(box, tmp_path):
    ps = load()
    proc, home = one_session(ps, box, tmp_path, 807, "s807")
    jobs = home / ".claude" / "jobs"
    (jobs / "pins.json").write_text(json.dumps(["cc000000"]))  # no state.json for this job
    rows, _ = precheck(ps, proc, home, fake_git(CLEAN)[0])
    assert rows[0]["pinned"] is None and rows[0]["unreadable"] == ["pins file"]
    (jobs / "cc000000").mkdir()
    (jobs / "cc000000" / "state.json").write_text(json.dumps({"sessionId": "someone-else"}))
    rows, _ = precheck(ps, proc, home, fake_git(CLEAN)[0])
    assert rows[0]["pinned"] is False and not rows[0]["unreadable"]  # control: resolved elsewhere


def test_precheck_bad_line_before_metadata_is_unreadable(box, tmp_path):
    ps = load()
    proc, home = one_session(ps, box, tmp_path, 808, "s808")
    path = home / ".claude" / "projects" / "-p" / "s808.jsonl"
    with open(path, "a") as f:
        f.write('{"type": "assistant", "message": {"stop_rea\n')
        f.write(json.dumps({"type": "system", "timestamp": iso(1)}) + "\n")
    rows, _ = precheck(ps, proc, home, fake_git(CLEAN)[0])
    assert "last entry" in rows[0]["unreadable"]


@pytest.mark.parametrize("field", ["content", "cwd"])
def test_precheck_wrong_json_types_mark_the_row_not_crash(box, tmp_path, field):
    ps = load()
    proc, home = box
    add_proc(proc, 809, SPARE + ["/s"])
    cwd = ["/w"] if field == "cwd" else str(tmp_path)
    (home / ".claude" / "sessions" / "809.json").write_text(
        json.dumps({"sessionId": "s809", "status": "idle", "cwd": cwd}))
    entry = assistant("done")
    if field == "content":
        entry["message"]["content"] = 5
    add_turns(home, "s809", [entry])
    rows, _ = precheck(ps, proc, home, fake_git(CLEAN)[0])
    want = "last entry" if field == "content" else "cwd missing"
    assert want in rows[0]["unreadable"]


# --- fail-closed follow-ups (five medium cases) -------------------------------------------------

def test_precheck_two_copies_that_disagree_on_the_last_turn_are_unreadable(box, tmp_path):
    ps = load()
    proc, home = one_session(ps, box, tmp_path, 901, "s901")
    add_turns(home, "s901", [assistant("old finished turn", hours=5)])
    other = home / ".claude" / "projects" / "-q"
    other.mkdir()
    # The newer copy is mid-turn: a timed tool_use, then a tool result with no timestamp.
    (other / "s901.jsonl").write_text(
        json.dumps(assistant("", stop="tool_use", hours=1)) + "\n"
        + json.dumps({"type": "user", "message": {"content": [{"type": "tool_result"}]}}) + "\n")
    rows, _ = precheck(ps, proc, home, fake_git(CLEAN)[0])
    r = rows[0]
    assert "last entry" in r["unreadable"] and r["last_stop"] is None  # never the older end_turn
    (other / "s901.jsonl").write_text(json.dumps(assistant("old finished turn", hours=5)) + "\n")
    rows, _ = precheck(ps, proc, home, fake_git(CLEAN)[0])
    assert rows[0]["last_stop"] == "end_turn" and not rows[0]["unreadable"]  # control: copies agree
    # Same type, stop and last 200 characters, but different text before that: still two last turns.
    (other / "s901.jsonl").write_text(json.dumps(assistant("A question for the owner? " + "same words " * 30, hours=5)) + "\n")
    add_turns(home, "s901", [assistant("All done. " + "same words " * 30, hours=5)])
    rows, _ = precheck(ps, proc, home, fake_git(CLEAN)[0])
    assert "last entry" in rows[0]["unreadable"] and rows[0]["last_stop"] is None


@pytest.mark.parametrize("where", ["cwd", "sub"])
def test_precheck_broken_git_file_is_unreadable_not_not_a_repo(box, tmp_path, where):
    ps = load()
    wt = tmp_path / "wt"
    (wt / "sub").mkdir(parents=True)
    (wt / ".git").write_text("gitdir: /gone/.git/worktrees/wt\n")
    cwd = wt if where == "cwd" else wt / "sub"
    proc, home = box
    add_proc(proc, 902, SPARE + ["/s"])
    (home / ".claude" / "sessions" / "902.json").write_text(
        json.dumps({"sessionId": "s902", "status": "idle", "cwd": str(cwd)}))
    add_turns(home, "s902", [assistant("done")])
    runner, _ = fake_git({"rev-parse": (128, "", "fatal: not a git repository: /gone/.git/worktrees/wt")})
    rows, _ = precheck(ps, proc, home, runner)
    assert rows[0]["git"] is None and rows[0]["unreadable"] == ["git"]


def test_precheck_pinned_job_with_an_empty_session_id_is_unknown(box, tmp_path):
    ps = load()
    proc, home = one_session(ps, box, tmp_path, 903, "s903")
    jobs = home / ".claude" / "jobs"
    (jobs / "pins.json").write_text(json.dumps(["cc000000"]))
    (jobs / "cc000000").mkdir()
    for bad in ("", None, 7):
        (jobs / "cc000000" / "state.json").write_text(json.dumps({"sessionId": bad}))
        rows, _ = precheck(ps, proc, home, fake_git(CLEAN)[0])
        assert rows[0]["pinned"] is None and rows[0]["unreadable"] == ["pins file"]


@pytest.mark.parametrize("kind", ["broken-link", "link"])
def test_precheck_jobs_folder_that_is_a_link_is_unreadable(box, tmp_path, kind):
    ps = load()
    proc, home = box
    add_proc(proc, 904, SPARE + ["/s"])
    (home / ".claude" / "sessions" / "904.json").write_text(
        json.dumps({"sessionId": "s904", "status": "idle", "cwd": str(tmp_path)}))
    add_turns(home, "s904", [assistant("done")])
    target = tmp_path / "real-jobs"
    if kind == "link":
        target.mkdir()
        (target / "pins.json").write_text("[]")
    (home / ".claude" / "jobs").symlink_to(target)
    rows, _ = precheck(ps, proc, home, fake_git(CLEAN)[0])
    assert rows[0]["pinned"] is None and rows[0]["unreadable"] == ["pins file"]


def test_run_git_as_turns_off_repo_commands_and_prompts(monkeypatch):
    ps = load()
    calls = []

    class Done:
        returncode, stdout, stderr = 0, "", ""
    monkeypatch.setattr(ps.subprocess, "run", lambda cmd, **k: calls.append((cmd, k)) or Done())
    ps.run_git_as(1000, 1000, "/home/x", "/w", "status")
    cmd, kw = calls[0]
    pairs = {cmd[i + 1] for i, a in enumerate(cmd[:-1]) if a == "-c"}
    assert {"core.fsmonitor=false", "core.hooksPath=/dev/null"} <= pairs
    assert "safe.directory=*" not in pairs  # the account's own ownership check stays on
    assert kw["env"]["GIT_NO_LAZY_FETCH"] == "1" and kw["env"]["GIT_TERMINAL_PROMPT"] == "0"
    assert cmd[-1] == "status"


@pytest.mark.skipif(not (os.path.exists("/usr/bin/git") or os.path.exists("/bin/git")) or os.getuid() == 0,
                    reason="run_git_as uses /usr/bin:/bin, and refuses root")
def test_git_state_never_runs_the_repo_fsmonitor_command(tmp_path):
    ps = load()
    repo, marker = tmp_path / "r", tmp_path / "ran"
    repo.mkdir()
    hook = tmp_path / "fsmon.sh"
    hook.write_text(f"#!/bin/sh\ntouch '{marker}'\nexit 1\n")
    hook.chmod(0o755)
    env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.com",
               GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.com")
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "one"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True, env=env, capture_output=True)
    (repo / "a.txt").write_text("x")
    subprocess.run(["git", "-C", str(repo), "config", "core.fsmonitor", str(hook)], check=True)
    subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], capture_output=True, env=env)
    assert marker.exists()  # positive control: plain git runs the repo's command
    marker.unlink()
    st = ps.git_state(str(repo), lambda *a: ps.run_git_as(os.getuid(), os.getgid(), str(tmp_path), str(repo), *a))
    assert st["git"] == "repo" and st["git_untracked"] == 1
    assert not marker.exists()
