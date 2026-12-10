"""Tests for session_pin.py. Every test uses a tmp HOME; the real ~/.claude is never touched."""
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, os.path.dirname(__file__))
import session_pin as sp  # noqa: E402

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "session_pin.py")
OWN = "5f6da67d"


def fake_meminfo(path, avail_gib):
    kb = int(avail_gib * 1024 * 1024)
    path.write_text(f"MemTotal:       65000000 kB\nMemFree:         1000000 kB\nMemAvailable:   {kb} kB\n")
    return path


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for k in ("CLAUDE_CONFIG_DIR", "CLAUDE_JOB_DIR", "CLAUDE_CODE_SESSION_ID",
              "SESSION_PIN_LOG", "SESSION_PIN_CAP", "SESSION_PIN_LOCK_WAIT", "CLAUDE_BIN"):
        monkeypatch.delenv(k, raising=False)
    # Plenty of memory unless a test says otherwise, so no test depends on the host's free memory.
    monkeypatch.setenv("SESSION_PIN_MEMINFO", str(fake_meminfo(tmp_path / "meminfo", 32)))
    cfg = tmp_path / ".claude"
    (cfg / "jobs").mkdir(parents=True)
    return cfg


def make_job(cfg, short, name="job", link=None, age_days=0.0, order=False):
    d = cfg / "jobs" / short
    d.mkdir(parents=True, exist_ok=True)
    state = {"name": name}
    if link is not None:
        state["linkScanPath"] = str(link)
    (d / "state.json").write_text(json.dumps(state))
    if order:
        (d / "order").write_text("1\n")
    t = time.time() - age_days * 86400
    os.utime(d / "state.json", (t, t))
    return d


def pins(cfg):
    return json.loads((cfg / "jobs" / "pins.json").read_text())


def set_pins(cfg, lst, mode=None):
    p = cfg / "jobs" / "pins.json"
    p.write_text(json.dumps(lst, indent=2))
    if mode:
        os.chmod(p, mode)
    return p


def log_text(cfg):
    p = cfg / "session-pin" / "pins.log"
    return p.read_text() if p.exists() else ""


def fake_claude(tmp_path, listing=None, fail=False, active=None):
    """Fake `claude agents --json [--all]`: `listing` for --all, `active` (default the same) without."""
    f = tmp_path / "fakebin" / "claude"
    f.parent.mkdir(exist_ok=True)
    if fail:
        f.write_text("#!/bin/sh\nexit 1\n")
    else:
        data = tmp_path / "fakebin" / "listing.json"
        data.write_text(json.dumps(listing))
        act = tmp_path / "fakebin" / "active.json"
        act.write_text(json.dumps(listing if active is None else active))
        f.write_text(f'#!/bin/sh\ncase "$*" in *--all*) cat {data} ;; *) cat {act} ;; esac\n')
    f.chmod(0o755)
    return str(f)


def run_sub(args, env_extra=None):
    e = dict(os.environ)
    e.update(env_extra or {})
    return subprocess.run([sys.executable, SCRIPT, *args], env=e, capture_output=True,
                          text=True, stdin=subprocess.DEVNULL)


# 1
def test_add_own_id_from_job_dir(env, monkeypatch):
    make_job(env, OWN)
    monkeypatch.setenv("CLAUDE_JOB_DIR", str(env / "jobs" / OWN))
    assert sp.main(["add", "--why", "keepalive"]) == 0
    assert pins(env) == [OWN]
    assert "\n  " in (env / "jobs" / "pins.json").read_text()
    assert re.search(rf"session-pin: add 5f6da67d \(1/{sp.cap()}\) why=keepalive", log_text(env))
    assert re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ session-pin: ", log_text(env))
    assert not (env / "jobs" / "pins.json.lock").exists()


# 2
def test_own_id_from_session_id(env, monkeypatch):
    make_job(env, OWN)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", OWN + "-1111-2222-3333-444455556666")
    assert sp.main(["add"]) == 0
    assert pins(env) == [OWN]


def test_no_own_id_errors(env, capsys):
    assert sp.main(["add"]) == 1
    assert "cannot tell this session's short id" in capsys.readouterr().err


def test_job_dir_wins_over_session_id(env, monkeypatch):
    make_job(env, OWN)
    monkeypatch.setenv("CLAUDE_JOB_DIR", str(env / "jobs" / OWN))
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "aaaaaaaa-rest")
    sp.main(["add"])
    assert pins(env) == [OWN]


# 3
def test_add_twice(env, capsys):
    make_job(env, OWN)
    assert sp.main(["add", OWN]) == 0
    assert sp.main(["add", OWN]) == 0
    assert pins(env) == [OWN]
    assert f"pin: {OWN} already pinned (1/{sp.cap()})" in capsys.readouterr().out


# 4
def ids(n):
    return [f"{i:08x}" for i in range(1, n + 1)]


def test_cap_refused(env, capsys):
    for i in ids(sp.cap()):
        make_job(env, i)
    make_job(env, "abcdef01")
    p = set_pins(env, ids(sp.cap()))
    before = p.read_bytes()
    assert sp.main(["add", "abcdef01"]) == 3
    assert p.read_bytes() == before
    assert f"WARN REFUSED add abcdef01: cap {sp.cap()} reached" in log_text(env)
    err = capsys.readouterr().err
    assert f"cap {sp.cap()} reached" in err and "00000001" in err
    assert len(pins(env)) == sp.cap()


def test_cap_refused_subprocess(env):
    for i in ids(sp.cap()):
        make_job(env, i)
    make_job(env, "abcdef01")
    set_pins(env, ids(sp.cap()))
    r = run_sub(["add", "abcdef01"])
    assert r.returncode == 3
    assert len(pins(env)) == sp.cap()


# 5
def test_add_without_job_dir(env, capsys):
    p = set_pins(env, ["bbbbbbbb"])
    before = p.read_bytes()
    assert sp.main(["add", "cccccccc"]) == 1
    assert "no job cccccccc" in capsys.readouterr().err
    assert p.read_bytes() == before


def test_add_invalid_id(env):
    p = set_pins(env, ["bbbbbbbb"])
    before = p.read_bytes()
    assert sp.main(["add", "NOTHEX!!"]) == 1
    assert sp.main(["add", "ABCDEF01"]) == 1
    assert p.read_bytes() == before


# 6
def test_remove_present_and_absent(env, capsys):
    set_pins(env, ["aaaaaaaa", "bbbbbbbb"])
    assert sp.main(["remove", "aaaaaaaa", "--why", "done"]) == 0
    assert pins(env) == ["bbbbbbbb"]
    assert f"remove aaaaaaaa (1/{sp.cap()}) why=done" in log_text(env)
    assert sp.main(["remove", "aaaaaaaa"]) == 0
    assert "pin: aaaaaaaa not pinned" in capsys.readouterr().out
    assert pins(env) == ["bbbbbbbb"]


# 7
def test_fresh_lock_held(env, monkeypatch):
    make_job(env, OWN)
    p = set_pins(env, ["bbbbbbbb"])
    before = p.read_bytes()
    lock = env / "jobs" / "pins.json.lock"
    lock.mkdir()
    monkeypatch.setenv("SESSION_PIN_LOCK_WAIT", "0.3")
    assert sp.main(["add", OWN]) == 1
    assert p.read_bytes() == before
    assert lock.is_dir()


# 8
def test_stale_lock_taken_over(env):
    make_job(env, OWN)
    lock = env / "jobs" / "pins.json.lock"
    lock.mkdir()
    t = time.time() - 10
    os.utime(lock, (t, t))
    assert sp.main(["add", OWN]) == 0
    assert pins(env) == [OWN]
    assert not lock.exists()


# 9
def test_concurrent_adds(env):
    shorts = [f"{i:08x}" for i in range(0xa0, 0xa0 + 12)]
    for s in shorts:
        make_job(env, s)
    procs = [subprocess.Popen([sys.executable, SCRIPT, "add", s], env=dict(os.environ),
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
             for s in shorts]
    for p in procs:
        p.communicate(timeout=60)
        assert p.returncode == 0
    assert sorted(pins(env)) == sorted(shorts)
    assert not (env / "jobs" / "pins.json.lock").exists()


# 10
def sweep_fixture(env, tmp_path):
    fresh_tr = tmp_path / "fresh.jsonl"
    fresh_tr.write_text("x")
    old_tr = tmp_path / "old.jsonl"
    old_tr.write_text("x")
    t8 = time.time() - 8 * 86400
    os.utime(old_tr, (t8, t8))
    six_tr = tmp_path / "six.jsonl"
    six_tr.write_text("x")
    t6 = time.time() - 6 * 86400
    os.utime(six_tr, (t6, t6))

    make_job(env, "00000001", "recent-live")                       # kept
    make_job(env, "00000002", "notlive")                           # not-live
    make_job(env, "00000003", "working-nopid")                     # kept
    make_job(env, "00000004", "pid0")                              # kept
    make_job(env, "00000005", "idle8", link=old_tr, age_days=8)    # idle-7d
    make_job(env, "00000006", "idle6", link=six_tr, age_days=6)    # kept
    make_job(env, "00000007", "transcript-recent", link=fresh_tr, age_days=9)  # kept
    make_job(env, "00000008", "notinlist")                         # kept
    # 00000009: no job dir -> gone ; "NOTHEX!!" -> invalid
    set_pins(env, ["00000001", "00000002", "00000003", "00000004", "00000005", "00000006",
                   "00000007", "00000008", "00000009", "NOTHEX!!"])
    # timeline.jsonl in the 8d job is old too
    tl = env / "jobs" / "00000005" / "timeline.jsonl"
    tl.write_text("x")
    os.utime(tl, (t8, t8))
    listing = [
        {"id": "00000001", "pid": 11, "state": "done"},
        {"id": "00000002", "state": "done", "name": "notlive"},
        {"id": "00000003", "pid": None, "state": "working"},
        {"id": "00000004", "pid": 0, "state": "done"},
        {"id": "00000005", "pid": 12, "state": "done"},
        {"id": "00000006", "pid": 13, "state": "done"},
        {"id": "00000007", "pid": 14, "state": "done"},
        {"pid": 99, "state": "done"},
    ]
    return listing



def check_sweep_result(env, out, log):
    assert pins(env) == ["00000001", "00000003", "00000004", "00000006", "00000007", "00000008"]
    s = ("sweep done, kept 6, unpinned 4 (gone 1, not-live 1, idle-7d 1, done-24h 0, invalid 1), "
         "live-check ok, 6/" + str(sp.cap()) + " pinned")
    assert s in out and s in log
    assert "unpin 00000002 reason=not-live name=notlive" in log
    assert "unpin 00000005 reason=idle-7d name=idle8" in log
    assert "unpin 00000009 reason=gone" in log
    assert "unpin NOTHEX!! reason=invalid" in log


def test_sweep_rules(env, tmp_path, monkeypatch, capsys):
    listing = sweep_fixture(env, tmp_path)
    monkeypatch.setenv("CLAUDE_BIN", fake_claude(tmp_path, listing))
    assert sp.main(["sweep"]) == 0
    check_sweep_result(env, capsys.readouterr().out, log_text(env))
    assert "sweep start" in log_text(env)


def test_sweep_rules_subprocess(env, tmp_path):
    listing = sweep_fixture(env, tmp_path)
    r = run_sub(["sweep"], {"CLAUDE_BIN": fake_claude(tmp_path, listing)})
    assert r.returncode == 0, r.stderr
    check_sweep_result(env, r.stdout, log_text(env))


# 11
def test_sweep_listing_fails(env, tmp_path, monkeypatch, capsys):
    sweep_fixture(env, tmp_path)
    monkeypatch.setenv("CLAUDE_BIN", fake_claude(tmp_path, fail=True))
    assert sp.main(["sweep"]) == 0
    out = capsys.readouterr().out
    assert pins(env) == ["00000001", "00000002", "00000003", "00000004", "00000006",
                         "00000007", "00000008"]
    assert ("sweep done, kept 7, unpinned 3 (gone 1, not-live 0, idle-7d 1, done-24h 0, invalid 1), "
            "live-check unknown, 7/" + str(sp.cap()) + " pinned") in out


def test_sweep_keeps_a_pin_the_active_listing_shows_live(env, tmp_path, monkeypatch, capsys):
    # resume-pickup's online rule: a pid (or `working`) in EITHER listing means live.
    listing = sweep_fixture(env, tmp_path)
    active = [{"id": "00000002", "pid": 77, "state": "blocked"}, {"id": "00000001", "pid": 11, "state": "done"}]
    monkeypatch.setenv("CLAUDE_BIN", fake_claude(tmp_path, listing, active=active))
    assert sp.main(["sweep"]) == 0
    assert "00000002" in pins(env)
    assert "not-live 0" in capsys.readouterr().out


def test_sweep_listing_with_no_live_row_is_unknown(env, tmp_path, monkeypatch, capsys):
    # The daemon is down (e.g. after a VM reboot): every row has no pid. That says nothing about
    # one session, so the not-live rule must not unpin everything.
    listing = [dict(r, pid=None, state="done") for r in sweep_fixture(env, tmp_path)]
    monkeypatch.setenv("CLAUDE_BIN", fake_claude(tmp_path, listing))
    assert sp.main(["sweep"]) == 0
    assert "00000002" in pins(env)
    assert "not-live 0" in capsys.readouterr().out and "live-check unknown" in log_text(env)


def test_sweep_listing_not_a_list_is_unknown(env, tmp_path, monkeypatch, capsys):
    sweep_fixture(env, tmp_path)
    monkeypatch.setenv("CLAUDE_BIN", fake_claude(tmp_path, {"oops": 1}))
    assert sp.main(["sweep"]) == 0
    assert "live-check unknown" in capsys.readouterr().out


# 12
def test_sweep_dry_run(env, tmp_path, monkeypatch, capsys):
    listing = sweep_fixture(env, tmp_path)
    monkeypatch.setenv("CLAUDE_BIN", fake_claude(tmp_path, listing))
    p = env / "jobs" / "pins.json"
    before = p.read_bytes()
    assert sp.main(["sweep", "--dry-run"]) == 0
    assert p.read_bytes() == before
    assert "would unpin 00000002 reason=not-live" in log_text(env)
    assert "(dry run)" in capsys.readouterr().out
    # The digest reads the newest " session-pin: sweep start"; a dry run must not look like one.
    assert " session-pin: sweep start " not in log_text(env)
    assert " session-pin: sweep done, " not in log_text(env)
    assert " session-pin: dry-run sweep start " in log_text(env)


# 13
def test_corrupt_pins(env):
    make_job(env, OWN)
    (env / "jobs" / "pins.json").write_text("{not json")
    assert sp.main(["add", OWN]) == 0
    assert pins(env) == [OWN]
    copies = list((env / "jobs").glob("pins.json.corrupt-*"))
    assert len(copies) == 1 and copies[0].read_text() == "{not json"
    assert "WARN" in log_text(env)


# 14
def test_order_and_mode_kept(env):
    make_job(env, "cccccccc")
    p = set_pins(env, ["bbbbbbbb", "aaaaaaaa"], mode=0o664)
    assert sp.main(["add", "cccccccc"]) == 0
    assert pins(env) == ["bbbbbbbb", "aaaaaaaa", "cccccccc"]
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o664


def test_duplicates_and_nonstrings_dropped(env):
    make_job(env, "cccccccc")
    set_pins(env, ["bbbbbbbb", 5, "bbbbbbbb", "aaaaaaaa"])
    sp.main(["add", "cccccccc"])
    assert pins(env) == ["bbbbbbbb", "aaaaaaaa", "cccccccc"]


# 15
def _stamp(days_ago):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(time.time() - days_ago * 86400, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_log_is_not_cut_to_1000_lines(env):
    # The old cap cut the log to 1000 lines past 2000; recovery.py pin/unpin must never shorten pins.log like that.
    make_job(env, OWN)
    lp = env / "session-pin" / "pins.log"
    lp.parent.mkdir()
    lp.write_text("".join(f"{_stamp(0.5)} session-pin: recent {i}\n" for i in range(3000)))
    assert sp.main(["add", OWN]) == 0
    lines = lp.read_text().splitlines()
    assert len(lines) == 3001 and "recent 0" in lines[0] and f"add {OWN}" in lines[-1]


def test_log_drops_entries_older_than_180_days_and_keeps_the_rest(env):
    make_job(env, OWN)
    lp = env / "session-pin" / "pins.log"
    lp.parent.mkdir()
    lp.write_text("a line with no date\n" + "".join(
        f"{_stamp(d)} session-pin: seeded {d}\n" for d in (200, 181.5, 179, 5)))
    assert sp.main(["add", OWN]) == 0
    text = lp.read_text()
    assert "seeded 200" not in text and "seeded 181.5" not in text
    assert "seeded 179" in text and "seeded 5" in text and "a line with no date" in text
    assert f"add {OWN}" in text.splitlines()[-1]
    assert not list(lp.parent.glob(".pins.log.*"))


def test_log_is_not_rewritten_inside_the_one_day_slack(env, monkeypatch):
    make_job(env, OWN)
    lp = env / "session-pin" / "pins.log"
    lp.parent.mkdir()
    lp.write_text("".join(f"{_stamp(d)} session-pin: seeded {d}\n" for d in (180.4, 5)))
    ino = lp.stat().st_ino
    real_bytes, real_text = sp.Path.read_bytes, sp.Path.read_text
    reads = []
    monkeypatch.setattr(sp.Path, "read_bytes", lambda self, *a, **k: (reads.append(self), real_bytes(self, *a, **k))[1])
    monkeypatch.setattr(sp.Path, "read_text", lambda self, *a, **k: (reads.append(self), real_text(self, *a, **k))[1])
    assert sp.main(["add", OWN]) == 0
    loaded = lp in reads  # nothing due: the log must not have been loaded whole
    assert not loaded
    assert "seeded 180.4" in lp.read_text() and lp.stat().st_ino == ino


def test_a_writer_waits_for_the_trim_swap_and_lands_in_the_new_file(env, monkeypatch):
    import threading
    make_job(env, OWN)
    lp = env / "session-pin" / "pins.log"
    lp.parent.mkdir()
    lp.write_text("".join(f"{_stamp(d)} session-pin: seeded {d}\n" for d in (200, 5)))
    real = sp.os.replace
    box = {}

    def replace_with_a_writer_waiting(src, dst):
        if str(dst) == str(lp):
            t = threading.Thread(target=lambda: sp.log("written while the trim swaps"))
            t.start()
            t.join(0.5)
            box["blocked"] = t.is_alive()
            box["thread"] = t
        real(src, dst)
    monkeypatch.setattr(sp.os, "replace", replace_with_a_writer_waiting)
    assert sp.main(["add", OWN]) == 0
    box["thread"].join(10)
    text = lp.read_text()
    assert box["blocked"] is True and "written while the trim swaps" in text and "seeded 200" not in text


# 16
def test_order_file_untouched(env, tmp_path, monkeypatch):
    make_job(env, "aaaaaaaa", order=True)
    make_job(env, "bbbbbbbb", order=True)
    set_pins(env, ["aaaaaaaa", "bbbbbbbb"])
    assert sp.main(["remove", "aaaaaaaa"]) == 0
    monkeypatch.setenv("CLAUDE_BIN", fake_claude(tmp_path, []))
    assert sp.main(["sweep"]) == 0
    assert (env / "jobs" / "aaaaaaaa" / "order").read_text() == "1\n"
    assert (env / "jobs" / "bbbbbbbb" / "order").read_text() == "1\n"


def test_list(env, tmp_path, monkeypatch, capsys):
    make_job(env, "00000001", "alpha")
    set_pins(env, ["00000001", "00000002"])
    monkeypatch.setenv("CLAUDE_BIN", fake_claude(tmp_path, [{"id": "00000001", "pid": 5, "state": "done"}]))
    assert sp.main(["list"]) == 0
    out = capsys.readouterr().out
    assert "00000001" in out and "live" in out and "alpha" in out
    assert "00000002" in out and "(no job)" in out


def test_config_dir_env(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "other"))
    assert sp.cfg_dir() == tmp_path / "other"


def test_sweep_counts_a_fresh_timeline_as_activity(env, tmp_path, monkeypatch):
    make_job(env, "0000000a", "timeline-fresh", age_days=9)
    (env / "jobs" / "0000000a" / "timeline.jsonl").write_text("x")
    make_job(env, "0000000b", "all-old", age_days=9)
    set_pins(env, ["0000000a", "0000000b"])
    listing = [{"id": "0000000a", "pid": 1, "state": "done"}, {"id": "0000000b", "pid": 2, "state": "done"}]
    monkeypatch.setenv("CLAUDE_BIN", fake_claude(tmp_path, listing))
    assert sp.main(["sweep"]) == 0
    assert pins(env) == ["0000000a"]


def test_sweep_asks_for_every_job_with_all(env, tmp_path, monkeypatch):
    seen = []
    real = subprocess.run

    def spy(cmd, **kw):
        seen.append(cmd)
        return real(cmd, **kw)
    monkeypatch.setattr(sp.subprocess, "run", spy)
    monkeypatch.setenv("CLAUDE_BIN", fake_claude(tmp_path, [{"id": "00000001", "pid": 1}]))
    sp.main(["sweep", "--dry-run"])
    assert [c[1:] for c in seen] == [["agents", "--json", "--all"], ["agents", "--json"]]


def test_cap_defaults_to_50(env):
    assert sp.cap() == 50


@pytest.mark.parametrize("val, want", [("7", 7), ("100", 100), ("0", 50), ("-3", 50), ("lots", 50), ("", 50)])
def test_cap_env_var(env, monkeypatch, val, want):
    monkeypatch.setenv("SESSION_PIN_CAP", val)
    assert sp.cap() == want


def test_cap_env_var_changes_the_refusal_point(env, monkeypatch, capsys):
    monkeypatch.setenv("SESSION_PIN_CAP", "2")
    for s in ("00000001", "00000002", "00000003"):
        make_job(env, s)
    assert sp.main(["add", "00000001"]) == 0
    assert sp.main(["add", "00000002"]) == 0
    assert sp.main(["add", "00000003"]) == 3
    assert pins(env) == ["00000001", "00000002"]
    assert "cap 2 reached" in capsys.readouterr().err


# ---------------------------------------------------------------- memory guard

def test_memory_guard_refuses_under_8_gib(env, tmp_path, monkeypatch, capsys):
    make_job(env, OWN)
    monkeypatch.setenv("SESSION_PIN_MEMINFO", str(fake_meminfo(tmp_path / "low", 7.5)))
    p = set_pins(env, ["bbbbbbbb"])
    before = p.read_bytes()
    assert sp.main(["add", OWN]) == 3
    assert p.read_bytes() == before
    msg = f"WARN REFUSED add {OWN}: memory guard, MemAvailable 7.5 GiB under 8 GiB"
    assert msg in log_text(env)
    assert msg in capsys.readouterr().err
    assert not (env / "jobs" / "pins.json.lock").exists()


def test_memory_guard_refuses_subprocess(env, tmp_path):
    make_job(env, OWN)
    set_pins(env, [])
    r = run_sub(["add", OWN], {"SESSION_PIN_MEMINFO": str(fake_meminfo(tmp_path / "low", 2))})
    assert r.returncode == 3
    assert "memory guard" in r.stderr
    assert pins(env) == []


def test_memory_guard_allows_at_or_over_8_gib(env, tmp_path, monkeypatch):
    make_job(env, OWN)
    monkeypatch.setenv("SESSION_PIN_MEMINFO", str(fake_meminfo(tmp_path / "ok", 8)))
    assert sp.main(["add", OWN]) == 0
    assert pins(env) == [OWN]
    assert "REFUSED" not in log_text(env)


@pytest.mark.parametrize("content", [None, "MemTotal: 1 kB\n", "MemAvailable: lots kB\n"])
def test_memory_guard_unreadable_meminfo_warns_and_pins(env, tmp_path, monkeypatch, content):
    make_job(env, OWN)
    mi = tmp_path / "odd-meminfo"
    if content is not None:
        mi.write_text(content)
    monkeypatch.setenv("SESSION_PIN_MEMINFO", str(mi))
    assert sp.main(["add", OWN]) == 0
    assert pins(env) == [OWN]
    log = log_text(env)
    assert f"WARN add {OWN}: MemAvailable unreadable" in log
    assert "REFUSED" not in log


def test_memory_guard_never_evicts_and_already_pinned_is_ok(env, tmp_path, monkeypatch, capsys):
    make_job(env, OWN)
    set_pins(env, ["bbbbbbbb", OWN])
    monkeypatch.setenv("SESSION_PIN_MEMINFO", str(fake_meminfo(tmp_path / "low", 1)))
    assert sp.main(["add", OWN]) == 0
    assert "already pinned" in capsys.readouterr().out
    assert pins(env) == ["bbbbbbbb", OWN]


def test_the_default_meminfo_is_proc(monkeypatch):
    monkeypatch.delenv("SESSION_PIN_MEMINFO", raising=False)
    assert sp.meminfo_file() == Path("/proc/meminfo")


# ---------------------------------------------------------------- early release (row closed, done 24 h)

def make_state(cfg, short, state, idle_h, name="job"):
    d = make_job(cfg, short, name)
    st = json.loads((d / "state.json").read_text())
    st["state"] = state
    (d / "state.json").write_text(json.dumps(st))
    t = time.time() - idle_h * 3600
    os.utime(d / "state.json", (t, t))
    return d


def early_fixture(env, tmp_path, monkeypatch):
    make_state(env, "a0000003", "blocked", 30)      # waiting on the user -> kept
    make_state(env, "a0000004", "done", 25)         # done + idle 25 h -> done-24h
    make_state(env, "a0000005", "done", 23)         # done + idle 23 h -> kept
    make_state(env, "a0000006", "blocked", 100)     # blocked + idle 100 h -> kept (old 7-day rule only)
    make_job(env, "a0000009")                       # no state key -> kept (state unknown)
    shorts = ["a0000003", "a0000004", "a0000005", "a0000006", "a0000009"]
    set_pins(env, shorts)
    listing = [{"id": s, "pid": 100 + i, "state": "done"} for i, s in enumerate(shorts)]
    monkeypatch.setenv("CLAUDE_BIN", fake_claude(tmp_path, listing))


def test_sweep_early_release_rules(env, tmp_path, monkeypatch, capsys):
    early_fixture(env, tmp_path, monkeypatch)
    assert sp.main(["sweep"]) == 0
    assert pins(env) == ["a0000003", "a0000005", "a0000006", "a0000009"]
    log = log_text(env)
    assert "unpin a0000004 reason=done-24h" in log
    s = ("sweep done, kept 4, unpinned 1 (gone 0, not-live 0, idle-7d 0, done-24h 1, invalid 0), "
         "live-check ok, 4/50 pinned")
    assert s in capsys.readouterr().out and s in log


def test_sweep_early_release_dry_run_writes_nothing(env, tmp_path, monkeypatch, capsys):
    early_fixture(env, tmp_path, monkeypatch)
    p = env / "jobs" / "pins.json"
    before = p.read_bytes()
    assert sp.main(["sweep", "--dry-run"]) == 0
    assert p.read_bytes() == before
    assert "would unpin a0000004 reason=done-24h" in log_text(env)


def test_sweep_keeps_a_working_session_idle_over_24h(env, tmp_path, monkeypatch, capsys):
    # done-24h is for `done` only: a `working` (or any other non-blocked) session idle 30 h stays.
    make_state(env, "e0000001", "working", 30)
    make_state(env, "e0000002", "done", 30)
    set_pins(env, ["e0000001", "e0000002"])
    monkeypatch.setenv("CLAUDE_BIN", fake_claude(tmp_path, [{"id": "e0000001", "pid": 1, "state": "working"},
                                                            {"id": "e0000002", "pid": 2, "state": "done"}]))
    assert sp.main(["sweep"]) == 0
    assert pins(env) == ["e0000001"]
    assert "e0000001" not in log_text(env)


@pytest.mark.parametrize("state", ["", 5, [], {"x": 1}, None])
def test_early_state_rejects_an_empty_or_non_string_state(env, state):
    d = make_job(env, "f0000001")
    (d / "state.json").write_text(json.dumps({"name": "x", "state": state}))
    assert sp.early_state("f0000001") is None


def test_still_due_rechecks_the_idle_7d_rule(env, tmp_path):
    make_job(env, "d0000001", age_days=9)
    assert sp.still_due("d0000001", "idle-7d")
    (env / "jobs" / "d0000001" / "timeline.jsonl").write_text("x")
    assert not sp.still_due("d0000001", "idle-7d")
    assert sp.still_due("d0000001", "gone")


# ---------- apply-time liveness recheck ----------

def _session_file(cfg, name, session_id, pid):
    d = cfg / "sessions"
    d.mkdir(exist_ok=True)
    (d / f"{name}.json").write_text(json.dumps({"sessionId": session_id, "pid": pid}))


def _not_live_pin(env, tmp_path, monkeypatch):
    d = make_job(env, "00000002", "notlive")
    st = json.loads((d / "state.json").read_text())
    st["sessionId"] = "00000002-aaaa-bbbb-cccc-000000000002"
    (d / "state.json").write_text(json.dumps(st))
    set_pins(env, ["00000002"])
    listing = [{"id": "00000002", "state": "done"}, {"id": "00000001", "pid": 11, "state": "done"}]
    monkeypatch.setenv("CLAUDE_BIN", fake_claude(tmp_path, listing))


def test_sweep_keeps_a_not_live_pin_that_is_live_at_apply_time(env, tmp_path, monkeypatch, capsys):
    _not_live_pin(env, tmp_path, monkeypatch)
    # A wake that landed after the listing was taken: a session file with a live pid.
    _session_file(env, "w", "00000002-aaaa-bbbb-cccc-000000000002", os.getpid())
    assert sp.main(["sweep"]) == 0
    assert pins(env) == ["00000002"]
    assert "keep 00000002 reason=live-at-apply" in log_text(env)
    assert "unpin 00000002" not in log_text(env)


def test_sweep_still_removes_a_not_live_pin_that_is_not_live_at_apply_time(env, tmp_path, monkeypatch, capsys):
    _not_live_pin(env, tmp_path, monkeypatch)
    # Dead pid and another session's live pid: neither keeps it.
    _session_file(env, "dead", "00000002-aaaa-bbbb-cccc-000000000002", 2 ** 22 + 12345)
    _session_file(env, "other", "99999999-aaaa-bbbb-cccc-000000000009", os.getpid())
    assert sp.main(["sweep"]) == 0
    assert pins(env) == []
    assert "unpin 00000002 reason=not-live" in log_text(env)
    assert "live-at-apply" not in log_text(env)


@pytest.fixture(autouse=True)
def bare_gcloud_name(monkeypatch):
    """The code resolves gcloud with shutil.which (gcloud.cmd on Windows). These tests
    assert the bare command name, so hide any gcloud on PATH from them."""
    import shutil

    real_which = shutil.which
    monkeypatch.setattr(
        shutil, "which", lambda name, *a, **k: None if name == "gcloud" else real_which(name, *a, **k)
    )


def test_log_never_trims_itself_main_does_once_after_the_command(env, monkeypatch):
    # Codex and Fable: log() runs inside the CLI's 5-second-stale pins.json lock; a trim there could outlast it.
    make_job(env, OWN)
    calls = []
    monkeypatch.setattr(sp, "trim_log", lambda: calls.append(sp.lock_dir().exists()))
    sp.log("one")
    sp.log("two")
    assert calls == []
    assert sp.main(["add", OWN]) == 0
    assert calls == [False]  # once per command, and the pins lock is already released


def test_the_count_threshold_is_the_smallest_line_log_writes():
    # log() writes a 20-byte stamp, " session-pin: " and a newline: 35 bytes before any message.
    assert sp.LOG_COUNT_BYTES == sp.LOG_MAX_LINES * 35


def test_a_log_write_never_waits_long_enough_to_outlast_the_pins_lock(env):
    # log() runs inside locked() on refusal paths; the CLI steals pins.json.lock after 5 s.
    import fcntl
    assert sp.LOG_LOCK_WAIT_S <= sp.STALE_LOCK_S / 2
    lp = env / "session-pin" / "pins.log"
    lp.parent.mkdir()
    held = open(lp.with_name("pins.log.lock"), "a+")
    fcntl.flock(held, fcntl.LOCK_EX)
    t0 = time.monotonic()
    try:
        sp.log("written while another process holds the log lock")
    finally:
        held.close()
    assert time.monotonic() - t0 < sp.STALE_LOCK_S / 2 + 1
    assert "written while another process holds" in lp.read_text()
