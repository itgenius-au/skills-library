"""Tests for memory_burst.py, on a fake /proc tree, a fake cgroup tree and a fake home folder."""
import importlib.util
import json
import os
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "memory_burst.py"
CLK = 100
UPTIME = 100_000.0
SPARE = ["claude", "bg-spare", "--bg-spare", "/run/x.claim.sock"]
as_root = pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0,
                             reason="root reads a mode 000 path, so the failure cannot be made")


def load():
    spec = importlib.util.spec_from_file_location("memory_burst", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def add_proc(proc, pid, age_s, args=SPARE, rss_kb=307200):
    d = proc / str(pid)
    d.mkdir(parents=True)
    (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in args) + b"\0")
    (d / "status").write_text(f"Name:\tclaude\nVmRSS:\t{rss_kb} kB\n")
    start_ticks = int((UPTIME - age_s) * CLK)
    rest = ["S", "1"] + ["0"] * 17 + [str(start_ticks), "0"]
    (d / "stat").write_text(f"{pid} (claude) " + " ".join(rest) + "\n")


def add_session(home, pid, status="idle"):
    (home / ".claude" / "sessions" / f"{pid}.json").write_text(
        json.dumps({"sessionId": f"s{pid}", "status": status, "name": "Customer name here"}))


def add_cgroup(root, rel, mem_gb, high="max", mx="max", oom=0):
    d = root / rel
    d.mkdir(parents=True)
    (d / "memory.current").write_text(str(int(mem_gb * 1073741824)))
    (d / "memory.high").write_text(str(high))
    (d / "memory.max").write_text(str(mx))
    (d / "memory.swap.current").write_text("0")
    (d / "memory.events").write_text(f"low 0\nhigh 0\nmax 0\noom 0\noom_kill {oom}\n")


@pytest.fixture
def box(tmp_path, monkeypatch):
    proc, home, cg = tmp_path / "proc", tmp_path / "home", tmp_path / "cg"
    proc.mkdir()
    (proc / "uptime").write_text(f"{UPTIME} 0.0\n")
    (home / ".claude" / "sessions").mkdir(parents=True)
    add_cgroup(cg, "system.slice/claude-remote-control-1.service", 4, high=47244640256, mx=51539607552)
    add_cgroup(cg, "system.slice/cron.service", 38, oom=3)
    mod = load()
    real = mod.accounts
    monkeypatch.setattr(mod, "accounts", lambda root: real(root, home_lookup=lambda uid: ("acct", str(home)), clk=CLK))
    run = lambda *extra: mod.main(["--proc-root", str(proc), "--cgroup-root", str(cg), *extra])
    return proc, home, cg, run


def test_burst_found_and_no_names_printed(box, capsys):
    proc, home, _, run = box
    for pid in range(100, 140):          # 40 sessions started 10 minutes ago: a burst (positive control)
        add_proc(proc, pid, 600)
        add_session(home, pid)
    add_proc(proc, 200, 3 * 86400)       # an old parent with no session file
    assert run() == 1
    out, err = capsys.readouterr()
    assert "BURST acct started=40" in out
    assert "ACCOUNT acct total=41" in out and "lt1h=40" in out and "gt24h=1" in out
    assert "sessions=40 status=idle:40" in out
    assert "Customer name here" not in out + err
    assert "burst=yes" in err


def test_old_sessions_are_not_a_burst(box, capsys):
    proc, home, _, run = box
    for pid in range(100, 140):
        add_proc(proc, pid, 8 * 3600)
        add_session(home, pid)
    assert run() == 0
    out, err = capsys.readouterr()
    assert "BURST" not in out and "burst=no" in err and "h6_24=40" in out


def test_threshold_and_window_flags(box, capsys):
    proc, home, _, run = box
    for pid in range(100, 105):
        add_proc(proc, pid, 1500)        # 25 minutes old
        add_session(home, pid)
    assert run("--burst", "5", "--window-min", "30") == 1
    assert run("--burst", "5", "--window-min", "20") == 0


def test_cgroup_without_limits_is_marked(box, capsys):
    _, _, _, run = box
    assert run() == 0
    out = capsys.readouterr().out
    cron = [l for l in out.splitlines() if "name=cron.service" in l][0]
    assert "limit=none" in cron and "mem_mb=38912" in cron and "oom_kills=3" in cron
    rc = [l for l in out.splitlines() if "claude-remote-control-1" in l][0]
    assert "limit=set" in rc and "high_mb=45056" in rc


def test_unreadable_cgroup_makes_the_verdict_unknown(box, capsys):
    proc, home, cg, run = box
    (cg / "system.slice/cron.service/memory.high").unlink()
    for pid in range(100, 140):
        add_proc(proc, pid, 600)
        add_session(home, pid)
    assert run() == 3
    out, err = capsys.readouterr()
    assert "name=cron.service UNREADABLE" in out
    assert "burst=UNKNOWN" in err and "burst=no" not in err


@as_root
def test_unreadable_session_file_is_unknown_not_clean(box, capsys):
    proc, home, _, run = box
    add_proc(proc, 100, 600)
    add_session(home, 100)
    os.chmod(home / ".claude" / "sessions" / "100.json", 0)
    assert run() == 3
    assert "burst=UNKNOWN" in capsys.readouterr().err


def test_malformed_session_file_is_named_and_unknown(box, capsys):
    proc, home, _, run = box
    add_proc(proc, 100, 600)
    (home / ".claude" / "sessions" / "100.json").write_text("{")
    assert run() == 3
    out, err = capsys.readouterr()
    assert "PROCESS pid=100 account=acct UNREADABLE what=session-file" in out
    assert "burst=UNKNOWN" in err


def test_truncated_stat_is_named_and_unknown(box, capsys):
    proc, home, _, run = box
    add_proc(proc, 100, 600)
    (proc / "100" / "stat").write_text("100 (claude) S\n")
    assert run() == 3
    out, err = capsys.readouterr()
    assert "PROCESS pid=100 account=? UNREADABLE what=process" in out
    assert "burst=UNKNOWN" in err


def test_cmdline_read_error_is_unknown_but_exit_is_not(box, capsys, monkeypatch):
    proc, home, _, run = box
    add_proc(proc, 100, 600)
    add_proc(proc, 101, 600)
    real_open = open

    def fake_open(path, *a, **k):
        p = str(path)
        if p.endswith("/100/cmdline"):
            raise PermissionError(13, "denied")
        if p.endswith("/101/cmdline"):
            raise FileNotFoundError(2, "gone")
        return real_open(path, *a, **k)

    monkeypatch.setattr("builtins.open", fake_open)
    assert run() == 3
    out, err = capsys.readouterr()
    assert "PROCESS pid=100 account=? UNREADABLE what=cmdline" in out
    assert "pid=101" not in out
    assert "unreadable=1" in err


def test_non_bg_spare_processes_are_ignored(box, capsys):
    proc, home, _, run = box
    add_proc(proc, 100, 600, args=["claude", "--resume", "x"])
    add_proc(proc, 101, 600, args=["python3", "--bg-spare"])
    assert run() == 0
    assert "ACCOUNT" not in capsys.readouterr().out


def test_missing_proc_is_a_usage_error(tmp_path, capsys):
    mod = load()
    assert mod.main(["--proc-root", str(tmp_path / "nope"), "--cgroup-root", str(tmp_path)]) == 2
    assert mod.main(["--burst", "0"]) == 2
