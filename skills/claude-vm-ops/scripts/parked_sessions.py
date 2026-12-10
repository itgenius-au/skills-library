#!/usr/bin/env python3
"""Read-only list of parked `claude bg-spare --bg-spare <socket>` processes on a Claude Code VM.

Usage: parked_sessions.py [-h] [--precheck]

Run as root on the VM (sudo -n python3 -I parked_sessions.py [--precheck] > <private file>). It does the three
checks of references/stalled-vm.md, Step D, for every bg-spare process of `claude`, and prints one
JSON object per process, longest quiet first:

- kind: "session" (its ~/.claude/sessions/<pid>.json names a sessionId), "parent" (the small
  process whose child is a listed session: pick the session row, not this one), "spare" (its claim
  socket is listening in /proc/net/unix), or "unknown" (none of these).
- account, pid, ppid, rss_mb, session_id, name, status, cwd.
- last_msg and quiet_h: the timestamp of the last user or assistant entry, read from the tail of
  the session's transcript only, and the hours since then. Never the file time: parked sessions
  get a metadata write about once an hour.
- unreadable: what could not be read or judged for this row ([] when nothing failed).

--precheck adds, for each session row, the checks to make before the owner is offered a session to
close (quiet and idle do not mean finished: a pickup agent parks and pins a session while it waits
on the owner's go):
- pinned: a job id in the account's ~/.claude/jobs/pins.json is this session's (the session id
  starts with it, or the job's state.json names this session id). False when the file does not
  exist. A pins file that is a link, not a regular file, over 1 MB, or not a list of job ids is
  unreadable, and so is a jobs folder that is a link, or a pinned job whose state.json names no
  session id (an empty one included). The daemon never retires a pinned job.
- last_type and last_stop: the type and stop_reason of the last user or assistant entry (sidechain
  entries skipped). An assistant entry with end_turn or stop_sequence is a finished turn. When the
  session has two transcript copies whose last entries differ, the row is "last entry" unreadable.
- last_tail: the last 200 characters of that entry's text, token-like strings redacted. It often
  holds a question or a plan for the owner, and can hold customer names.
- git, git_dirty, git_untracked, git_unpushed: the state of the session's cwd, read by running git
  AS THE ACCOUNT, never as root (a repository's config can run commands; a root-owned process is
  refused), with the repository's fsmonitor, hooks, pager, ssh and gpg commands turned off, no
  system or global config, and no prompts or lazy fetches. git is "repo", "not a repo" (git found no
  repository at all, and cwd has no .git entry) or "cwd missing"; a .git file that points to removed
  metadata is "git" unreadable. git_unpushed counts commits on HEAD that are on no remote. Untracked
  files and submodule changes are counted whatever the repository's own status settings say, and
  global ignore files are not read, so the count can be higher than the account sees.
A check that fails adds "pins file", "last entry", "cwd missing" or "git" to unreadable.

A SUMMARY line goes to stderr. Exit 0 when every check could be read. Exit 3 when a check failed:
/proc/net/unix, a process, a session file, the projects folder, a transcript, or a session with no
message time in its transcript tail. Read the rows whose "unreadable" field is set by hand. Exit 2
is a usage error, or a /proc that cannot be listed.

Session names can hold customer names. Token-like strings in a name are replaced with [REDACTED]
(the same patterns as vm_sessions.py); cwd, status and account print as they are. Write the output
to a private path outside any repository, and delete it when you are done. It never writes, kills,
signals or messages anything.
"""
import argparse
import errno
import json
import os
import pwd
import re
import stat
import subprocess
import sys
import time
from datetime import datetime

LISTENING = "00010000"
TAIL_BYTES = 65536
SK_RE = re.compile(r"sk-ant-\S*")
LONG_RUN_RE = re.compile(r"[A-Za-z0-9_.=+/-]{32,}")
JOB_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
MAX_SMALL_JSON = 1 << 20
# The house list of jobs_sweep.py, less safe.directory=*: git runs as the account here, so git's own
# ownership check stays on (a repository owned by someone else is "git" unreadable).
GIT_FLAGS = [
    "--no-optional-locks",
    "-c", "core.fsmonitor=false",
    "-c", "core.hooksPath=/dev/null",
    "-c", "core.pager=cat",
    "-c", "core.sshCommand=/bin/false",
    "-c", "core.attributesFile=/dev/null",
    "-c", "core.excludesFile=/dev/null",
    "-c", "protocol.allow=never",
    "-c", "log.showSignature=false",
    "-c", "gpg.program=/bin/false",
]
NOT_A_REPO = "not a git repository (or any"  # git's own words when no repository is found at all


def redact(text):
    return LONG_RUN_RE.sub("[REDACTED]", SK_RE.sub("[REDACTED]", text))


def listening_paths(text):
    """Socket paths with at least one listening entry in the text of /proc/net/unix.

    One path can appear several times (the listener and its connections), so any listening
    entry counts."""
    out = set()
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) >= 8 and parts[3] == LISTENING:
            out.add(parts[7])
    return out


def tail_entries(path, tail_bytes=TAIL_BYTES):
    """The JSON object entries of the file's tail, last first.

    Reads at most tail_bytes + 1 bytes. Drops the first line only when it is cut. Raises OSError
    when the file cannot be read."""
    with open(path, "rb") as f:
        size = f.seek(0, os.SEEK_END)
        start = max(0, size - tail_bytes - 1)
        f.seek(start)
        data = f.read(size - start)
    lines = data.split(b"\n")
    if start > 0:
        # data[0] is the byte before the tail: a newline there means the tail starts on a whole line.
        lines = [lines[0][1:]] + lines[1:] if data[:1] == b"\n" else lines[1:]
    out = []
    for raw in reversed(lines):
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if isinstance(e, dict):
            out.append(e)
    return out


def last_message_ts(path, tail_bytes=TAIL_BYTES):
    """Timestamp of the last user or assistant entry in the file's tail, or None."""
    for e in tail_entries(path, tail_bytes):
        if e.get("type") in ("user", "assistant") and e.get("timestamp"):
            return str(e["timestamp"])
    return None


def last_entry_strict(path, tail_bytes=TAIL_BYTES):
    """The last non-sidechain user or assistant entry, for --precheck. Raises ValueError when a line
    after it (or the line itself) is not a whole JSON object, or when the tail holds no such entry.
    Raises OSError when the file cannot be read."""
    with open(path, "rb") as f:
        size = f.seek(0, os.SEEK_END)
        start = max(0, size - tail_bytes - 1)
        f.seek(start)
        data = f.read(size - start)
    lines = data.split(b"\n")
    if start > 0:
        lines = [lines[0][1:]] + lines[1:] if data[:1] == b"\n" else lines[1:]
    for raw in reversed(lines):
        if not raw.strip():
            continue
        try:
            e = json.loads(raw)
        except ValueError:
            raise ValueError("a line after the last turn cannot be read") from None
        if not isinstance(e, dict):
            raise ValueError("a line is not a JSON object")
        if e.get("type") in ("user", "assistant") and not e.get("isSidechain"):
            return e
    raise ValueError("no user or assistant entry in the tail")




def entry_text(e, keep=200):
    """The last `keep` characters of an entry's text, whitespace collapsed and redacted."""
    m = e.get("message") if isinstance(e.get("message"), dict) else {}
    c = m.get("content")
    if isinstance(c, str):
        txt = c
    else:
        txt = " ".join(x.get("text", "") for x in (c or [])
                       if isinstance(x, dict) and x.get("type") == "text" and isinstance(x.get("text"), str))
    return redact(" ".join(txt.split()))[-keep:]


def read_small_json(path):
    """Parse a small regular file read as root, without following a link or blocking on a FIFO.

    Raises FileNotFoundError when nothing is there, ValueError for a link, a non-regular file, a file
    over MAX_SMALL_JSON or bad JSON, and OSError for other read errors."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if os.path.islink(path):
            raise ValueError("broken link") from None
        raise
    except OSError as e:
        if e.errno == errno.ELOOP:
            raise ValueError("a link, not a file") from None
        raise
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_size > MAX_SMALL_JSON:
            raise ValueError("not a small regular file")
        return json.loads(f.read(MAX_SMALL_JSON + 1))


def is_pinned(home, sid):
    """True when a pinned job of ~/.claude/jobs/pins.json is this session.

    A job is this session when the session id starts with the job id, or the job's state.json names
    the session id (a resumed job can get a new session id). False when pins.json does not exist, or
    when every pinned job resolves to another session. A pinned job whose state.json or session id
    cannot be read, or that names an empty session id, makes the answer unknown (ValueError) unless
    another job matches. A jobs folder that is a link, or a folder above pins.json that is not a
    folder, is unknown too. Raises OSError or ValueError when a file cannot be trusted."""
    claude = os.path.join(home, ".claude")
    jobs = os.path.join(claude, "jobs")
    if os.path.islink(jobs):
        raise ValueError("the jobs folder is a link")
    for d in (claude, jobs):
        # A broken link or a file in place of a folder must not read as "no pins file".
        if os.path.lexists(d) and not os.path.isdir(d):
            raise ValueError("a folder above pins.json is not a folder")
    try:
        pins = read_small_json(os.path.join(jobs, "pins.json"))
    except FileNotFoundError:
        if os.path.lexists(jobs) and not os.path.isdir(jobs):
            raise ValueError("the jobs folder changed during the read") from None
        return False
    if not isinstance(pins, list) or not all(isinstance(p, str) and JOB_ID_RE.fullmatch(p) for p in pins):
        raise ValueError("pins.json is not a list of job ids")
    unresolved = False
    for short in pins:
        if sid.startswith(short):
            return True
        try:
            st = read_small_json(os.path.join(jobs, short, "state.json"))
        except FileNotFoundError:
            unresolved = True
            continue
        if not isinstance(st, dict) or not isinstance(st.get("sessionId"), str) or not st["sessionId"]:
            unresolved = True
            continue
        if st["sessionId"] == sid:
            return True
    if unresolved:
        raise ValueError("a pinned job's session id cannot be read")
    return False


def run_git_as(uid, gid, home, cwd, *args):
    """(returncode, stdout, stderr) of git run as uid:gid in cwd, never as root. Raises OSError (a
    root-owned process included) or subprocess.TimeoutExpired."""
    if uid == 0 or gid == 0:
        raise OSError("refusing to run git as root")
    kw = dict(user=uid, group=gid)
    if os.geteuid() == 0:
        kw["extra_groups"] = []
    p = subprocess.run(["git", *GIT_FLAGS, "-C", cwd, *args], capture_output=True, text=True, timeout=30,
                       env={"HOME": home, "PATH": "/usr/bin:/bin", "GIT_OPTIONAL_LOCKS": "0",
                            "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null",
                            "GIT_ATTR_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0",
                            "GIT_NO_LAZY_FETCH": "1"}, **kw)
    return p.returncode, p.stdout.strip(), p.stderr.strip()


def git_state(cwd, run):
    """git, git_dirty, git_untracked, git_unpushed for cwd. run(*args) -> (rc, stdout, stderr).
    Raises ValueError when git answers in a way that cannot be judged: only git's own "not a git
    repository (or any ...)", with no .git entry in cwd, counts as not a repo. A .git file that
    points to removed metadata says "not a git repository: <target>", in cwd and in its subfolders."""
    out = dict(git=None, git_dirty=None, git_untracked=None, git_unpushed=None)
    if not isinstance(cwd, str) or not cwd or not os.path.isdir(cwd):
        out["git"] = "cwd missing"
        return out
    rc, top, err = run("rev-parse", "--is-inside-work-tree")
    if rc == 128 and NOT_A_REPO in err.lower() and not os.path.lexists(os.path.join(cwd, ".git")):
        out["git"] = "not a repo"
        return out
    if rc != 0 or top != "true":
        raise ValueError("git rev-parse failed")
    rc, st, _ = run("status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none")
    if rc != 0:
        raise ValueError("git status failed")
    lines = [ln for ln in st.splitlines() if ln]
    rc, n, _ = run("rev-list", "--count", "HEAD", "--not", "--remotes")
    if rc != 0 or not n.isdigit():
        raise ValueError("git rev-list failed")
    out.update(git="repo", git_dirty=sum(1 for ln in lines if not ln.startswith("??")),
               git_untracked=sum(1 for ln in lines if ln.startswith("??")), git_unpushed=int(n))
    return out


def hours_since(ts, now):
    try:
        t = datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except (ValueError, AttributeError):
        return None
    return round((now - t) / 3600, 1)


def bg_spare_socket(args):
    """The claim socket path of a claude bg-spare command line, '' when absent, None otherwise."""
    if not args or "--bg-spare" not in args or not os.path.basename(args[0]).startswith("claude"):
        return None
    i = args.index("--bg-spare")
    return args[i + 1] if i + 1 < len(args) else ""


def home_of(uid):
    pw = pwd.getpwuid(uid)
    return pw.pw_name, pw.pw_dir


def read_proc(base):
    """(args, uid, ppid, rss_kb) of one process. Raises OSError or ValueError."""
    with open(os.path.join(base, "cmdline"), "rb") as f:
        args = [a.decode(errors="replace") for a in f.read().split(b"\0") if a]
    uid = os.stat(base).st_uid
    ppid, rss = None, 0
    with open(os.path.join(base, "status")) as f:
        for line in f:
            if line.startswith("PPid:"):
                ppid = int(line.split()[1])
            elif line.startswith("VmRSS:"):
                rss = int(line.split()[1])
    return args, uid, ppid, rss


def transcripts(home, sid):
    """(paths, error). error is set when a folder could not be listed."""
    root = os.path.join(home, ".claude", "projects")
    paths, err = [], None
    try:
        folders = os.listdir(root)
    except FileNotFoundError:
        return [], None
    except OSError:
        return [], "projects folder"
    for d in folders:
        p = os.path.join(root, d, f"{sid}.jsonl")
        try:
            os.stat(p)
            paths.append(p)
        except FileNotFoundError:
            continue
        except NotADirectoryError:
            continue
        except OSError:
            err = "projects folder"
    return paths, err


def account_gid(uid):
    return pwd.getpwuid(uid).pw_gid


def scan(proc_root="/proc", home_lookup=None, now=None, precheck=False, git_runner=None, gid_lookup=None):
    """Return (rows, net_unix_ok). Rows are sorted longest quiet first. Raises OSError when
    proc_root cannot be listed. precheck adds the --precheck columns to session rows; git_runner
    (uid, gid, home, cwd, *args) -> (rc, stdout) and gid_lookup(uid) are for tests."""
    home_lookup = home_lookup or home_of
    git_runner = git_runner or run_git_as
    gid_lookup = gid_lookup or account_gid
    now = time.time() if now is None else now
    try:
        with open(os.path.join(proc_root, "net", "unix")) as f:
            listening = listening_paths(f.read())
        net_ok = True
    except OSError:
        listening, net_ok = set(), False
    rows = []
    for d in os.listdir(proc_root):
        if not d.isdigit():
            continue
        base = os.path.join(proc_root, d)
        try:
            with open(os.path.join(base, "cmdline"), "rb") as f:
                first = [a.decode(errors="replace") for a in f.read().split(b"\0") if a]
        except OSError:
            continue  # the process exited before we read it
        sock = bg_spare_socket(first)
        if sock is None:
            continue
        row = dict(kind="unknown", account=None, pid=int(d), ppid=None, rss_mb=None, session_id=None,
                   name=None, status=None, cwd=None, last_msg=None, quiet_h=None, unreadable=[])
        if not net_ok:
            row["unreadable"].append("/proc/net/unix")
        try:
            _, uid, row["ppid"], rss = read_proc(base)
            row["rss_mb"] = rss // 1024
        except (OSError, ValueError):
            if not os.path.exists(base):
                continue  # it exited mid-scan
            row["unreadable"].append("process")
            rows.append(row)
            continue
        try:
            row["account"], home = home_lookup(uid)
        except KeyError:
            row["account"], home = str(uid), None
        if sock in listening:
            row["kind"] = "spare"
        if home is None:
            row["unreadable"].append("session folder")
        else:
            sess = os.path.join(home, ".claude", "sessions", f"{d}.json")
            try:
                with open(sess) as f:
                    s = json.load(f)
                if isinstance(s, dict) and s.get("sessionId"):
                    row.update(kind="session", session_id=str(s["sessionId"]),
                               name=redact(str(s["name"])) if s.get("name") else None,
                               status=s.get("status"), cwd=s.get("cwd"))
            except OSError as e:
                if e.errno != errno.ENOENT:
                    row["unreadable"].append("session file")
            except ValueError:
                row["unreadable"].append("session file")
        if row["session_id"]:
            paths, err = transcripts(home, row["session_id"])
            if err:
                row["unreadable"].append(err)
            no_time = False
            for t in paths:
                try:
                    ts = last_message_ts(t)
                except OSError:
                    row["unreadable"].append("transcript")
                    continue
                if not ts:
                    no_time = True  # this copy could hold newer activity than the others
                elif row["last_msg"] is None or ts > row["last_msg"]:
                    row["last_msg"] = ts
            if row["last_msg"]:
                row["quiet_h"] = hours_since(row["last_msg"], now)
            if row["quiet_h"] is None or no_time:
                row["unreadable"].append("no message time")
            if precheck:
                precheck_row(row, uid, home, paths, git_runner, gid_lookup)
        rows.append(row)
    session_ppids = {r["ppid"] for r in rows if r["kind"] == "session"}
    for r in rows:
        if r["kind"] == "unknown" and r["pid"] in session_ppids:
            r["kind"] = "parent"
    rows.sort(key=lambda r: (-(r["quiet_h"] if r["quiet_h"] is not None else -1), r["pid"]))
    return rows, net_ok


def precheck_row(row, uid, home, paths, git_runner, gid_lookup):
    """Add the --precheck columns to one session row, in place."""
    row.update(pinned=None, last_type=None, last_stop=None, last_tail=None)
    try:
        row["pinned"] = is_pinned(home, row["session_id"])
    except (OSError, ValueError):
        row["unreadable"].append("pins file")
    best, cut, seen = None, False, set()
    for t in paths:
        try:
            e = last_entry_strict(t)
            seen.add(json.dumps(e, sort_keys=True))  # the whole entry: a shown tail can hide a difference
        except (OSError, ValueError, TypeError):
            cut = True
            continue
        best = e
    # Two copies that end differently cannot be ordered safely: a newer copy's last entry can have no
    # timestamp. Never pick one; the owner reads both by hand.
    if best is None or cut or len(seen) > 1:
        row["unreadable"].append("last entry")
    else:
        try:
            m = best.get("message") if isinstance(best.get("message"), dict) else {}
            row.update(last_type=best.get("type"), last_stop=m.get("stop_reason"), last_tail=entry_text(best))
        except (TypeError, AttributeError):
            row.update(last_type=None, last_stop=None, last_tail=None)
            row["unreadable"].append("last entry")
    row.update(git=None, git_dirty=None, git_untracked=None, git_unpushed=None)
    try:
        gid = gid_lookup(uid)
    except KeyError:
        row["unreadable"].append("git")
        return
    try:
        row.update(git_state(row["cwd"], lambda *a: git_runner(uid, gid, home, row["cwd"], *a)))
    except (OSError, ValueError, subprocess.TimeoutExpired):
        row["unreadable"].append("git")
        return
    if row["git"] == "cwd missing":
        row["unreadable"].append("cwd missing")


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Read-only list of parked bg-spare processes (claude-vm-ops stalled-vm.md Step D). "
                    "Run as root. Prints one JSON object per process. Names can hold customer names: "
                    "write the output to a private path outside any repository and delete it when done.")
    ap.add_argument("--proc-root", default="/proc", help=argparse.SUPPRESS)
    ap.add_argument("--precheck", action="store_true",
                    help="also read each session's pin, last turn, last message tail and git state "
                         "(git runs as the account). Use before offering sessions to close.")
    a = ap.parse_args(argv)
    try:
        rows, net_ok = scan(a.proc_root, precheck=a.precheck)
    except OSError as e:
        print(f"ERROR: cannot list {a.proc_root}: {e}", file=sys.stderr)
        return 2
    for r in rows:
        print(json.dumps(r))
    bad = sum(1 for r in rows if r["unreadable"])
    kinds = {k: sum(1 for r in rows if r["kind"] == k) for k in ("session", "parent", "spare", "unknown")}
    print(f"SUMMARY total={len(rows)} rss_gb={sum(r['rss_mb'] or 0 for r in rows) / 1024:.1f} "
          + " ".join(f"{k}={v}" for k, v in kinds.items())
          + f" unreadable={bad} net_unix={'ok' if net_ok else 'UNREADABLE'}", file=sys.stderr)
    return 3 if bad or not net_ok else 0


if __name__ == "__main__":
    sys.exit(main())
