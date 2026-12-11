#!/usr/bin/env python3
"""Read-only memory and session-burst check for a starved Claude Code VM.

Usage: memory_burst.py [--burst N] [--window-min M]

Run as root on the VM (sudo -n python3 -I memory_burst.py). It reads /proc and the cgroup tree once
and prints two parts:

- CGROUP lines: memory, swap, MemoryHigh, MemoryMax, `high` throttle events and `oom_kill` events for
  every claude-remote-control*.service, for cron.service, and for each user-*.slice. `limit=none` marks
  a cgroup with no MemoryHigh and no MemoryMax (cron.service on the reference VM, where parked
  `claude bg-spare` sessions run).
- ACCOUNT lines: per account, the parked `claude bg-spare` processes with their memory, an age
  histogram (<1h, 1-6h, 6-24h, >24h, from the process start time) and the session statuses read from
  ~/.claude/sessions/<pid>.json. A process with a sessionId there counts as a session; the others are
  parents or spares.

An UNREADABLE line (CGROUP or PROCESS) names each item that could not be read. A BURST line names each account that started at least N sessions (default 30) in the last M minutes
(default 60). It prints no session names, so the output holds no customer names.

Exit 0: no burst, everything read. Exit 1: a burst. Exit 3: something could not be read, so the
verdict is UNKNOWN (a BURST line can still print). Exit 2: usage error, or /proc cannot be listed.
It never writes, kills, signals or messages anything.
"""
import argparse
import errno
import glob
import json
import os
import pwd
import sys

BUCKETS = (("lt1h", 0, 3600), ("h1_6", 3600, 6 * 3600), ("h6_24", 6 * 3600, 24 * 3600),
           ("gt24h", 24 * 3600, float("inf")))


def read(path):
    with open(path) as f:
        return f.read()


def to_mb(v):
    """'max' stays 'max'; a byte count becomes MB. Raises ValueError on anything else."""
    v = v.strip()
    return v if v == "max" else int(v) // 1048576


def cgroup_row(path):
    """One cgroup's numbers. Raises OSError or ValueError when a file is missing or malformed."""
    ev = {}
    for line in read(os.path.join(path, "memory.events")).splitlines():
        parts = line.split()
        if len(parts) == 2:
            ev[parts[0]] = int(parts[1])
    high = to_mb(read(os.path.join(path, "memory.high")))
    mx = to_mb(read(os.path.join(path, "memory.max")))
    try:
        swap = to_mb(read(os.path.join(path, "memory.swap.current")))
    except FileNotFoundError:
        swap = 0  # swap accounting off: not an error
    return dict(name=os.path.basename(path), mem_mb=to_mb(read(os.path.join(path, "memory.current"))),
                swap_mb=swap, high_mb=high, max_mb=mx, high_events=ev.get("high", 0),
                oom_kills=ev.get("oom_kill", 0), limit="none" if high == "max" and mx == "max" else "set")


def cgroups(root):
    """(rows, unreadable names)."""
    paths = sorted(glob.glob(os.path.join(root, "system.slice", "claude-remote-control*.service")))
    paths.append(os.path.join(root, "system.slice", "cron.service"))
    paths += sorted(glob.glob(os.path.join(root, "user.slice", "user-*.slice")))
    rows, bad = [], []
    for p in paths:
        try:
            rows.append(cgroup_row(p))
        except (OSError, ValueError):
            bad.append(os.path.basename(p))
    return rows, bad


def proc_age(base, uptime, clk):
    """Seconds since the process started. Raises OSError or ValueError."""
    st = read(os.path.join(base, "stat"))
    fields = st[st.rindex(")") + 2:].split()
    return uptime - int(fields[19]) / clk


def home_of(uid):
    pw = pwd.getpwuid(uid)
    return pw.pw_name, pw.pw_dir


def exited(err):
    """True when the error means the process is gone, not that its file could not be read."""
    return isinstance(err, OSError) and err.errno in (errno.ENOENT, errno.ESRCH)


def accounts(proc_root, home_lookup=None, clk=None):
    """(per-account dict, unreadable list of (pid, account, what), session ages). Raises OSError
    when proc_root cannot be listed."""
    home_lookup = home_lookup or home_of
    clk = clk or os.sysconf("SC_CLK_TCK")
    uptime = float(read(os.path.join(proc_root, "uptime")).split()[0])
    acc, bad, ages = {}, [], {}
    for d in os.listdir(proc_root):
        if not d.isdigit():
            continue
        base = os.path.join(proc_root, d)
        try:
            with open(os.path.join(base, "cmdline"), "rb") as f:
                args = [a.decode(errors="replace") for a in f.read().split(b"\0") if a]
        except OSError as e:
            if not exited(e):
                bad.append((d, "?", "cmdline"))
            continue
        if not args or "--bg-spare" not in args or not os.path.basename(args[0]).startswith("claude"):
            continue
        try:
            uid = os.stat(base).st_uid
            age = proc_age(base, uptime, clk)
            rss = 0
            for line in read(os.path.join(base, "status")).splitlines():
                if line.startswith("VmRSS:"):
                    rss = int(line.split()[1]) // 1024
        except (OSError, ValueError, IndexError) as e:
            if not exited(e):
                bad.append((d, "?", "process"))
            continue
        try:
            name, home = home_lookup(uid)
        except KeyError:
            name, home = str(uid), None
        a = acc.setdefault(name, dict(total=0, rss_mb=0, sessions=0, statuses={},
                                      **{b[0]: 0 for b in BUCKETS}))
        a["total"] += 1
        a["rss_mb"] += rss
        for label, lo, hi in BUCKETS:
            if lo <= age < hi:
                a[label] += 1
        if home is None:
            bad.append((d, name, "home"))
            continue
        try:
            s = json.loads(read(os.path.join(home, ".claude", "sessions", f"{d}.json")))
        except OSError as e:
            if e.errno != errno.ENOENT:
                bad.append((d, name, "session-file"))
            continue
        except ValueError:
            bad.append((d, name, "session-file"))
            continue
        if isinstance(s, dict) and s.get("sessionId"):
            a["sessions"] += 1
            st = str(s.get("status") or "none")
            a["statuses"][st] = a["statuses"].get(st, 0) + 1
            ages.setdefault(name, []).append(age)
    return acc, bad, ages


def main(argv=None):
    ap = argparse.ArgumentParser(description="Read-only memory and session-burst check (claude-vm-ops "
                                 "stalled-vm.md Step C). Run as root. Prints no session names.")
    ap.add_argument("--burst", type=int, default=30, help="sessions started in the window that count as a burst")
    ap.add_argument("--window-min", type=int, default=60, help="the burst window in minutes")
    ap.add_argument("--proc-root", default="/proc", help=argparse.SUPPRESS)
    ap.add_argument("--cgroup-root", default="/sys/fs/cgroup", help=argparse.SUPPRESS)
    a = ap.parse_args(argv)
    if a.burst < 1 or a.window_min < 1:
        print("ERROR: --burst and --window-min must be 1 or more", file=sys.stderr)
        return 2
    try:
        acc, bad_proc, ages = accounts(a.proc_root)
    except (OSError, ValueError) as e:
        print(f"ERROR: cannot read {a.proc_root}: {e}", file=sys.stderr)
        return 2
    rows, bad_cg = cgroups(a.cgroup_root)
    for r in rows:
        print("CGROUP " + " ".join(f"{k}={v}" for k, v in r.items()))
    for name in bad_cg:
        print(f"CGROUP name={name} UNREADABLE")
    for pid, name, what in bad_proc:
        print(f"PROCESS pid={pid} account={name} UNREADABLE what={what}")
    for name in sorted(acc):
        v = acc[name]
        st = ",".join(f"{k}:{n}" for k, n in sorted(v["statuses"].items())) or "-"
        print(f"ACCOUNT {name} total={v['total']} rss_mb={v['rss_mb']} lt1h={v['lt1h']} h1_6={v['h1_6']} "
              f"h6_24={v['h6_24']} gt24h={v['gt24h']} sessions={v['sessions']} status={st}")
    window = a.window_min * 60
    burst = []
    for name in sorted(ages):
        n = sum(1 for x in ages[name] if x < window)
        if n >= a.burst:
            burst.append(name)
            print(f"BURST {name} started={n} sessions in the last {a.window_min} min")
    unreadable = len(bad_proc) + len(bad_cg)
    verdict = "UNKNOWN" if unreadable else ("yes" if burst else "no")
    print(f"SUMMARY burst={verdict} accounts={len(acc)} parked_rss_gb="
          f"{sum(v['rss_mb'] for v in acc.values()) / 1024:.1f} unreadable={unreadable}", file=sys.stderr)
    if unreadable:
        return 3
    return 1 if burst else 0


if __name__ == "__main__":
    sys.exit(main())
