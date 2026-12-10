#!/usr/bin/env python3
"""Add, remove, list and sweep Claude Code session pins (~/.claude/jobs/pins.json).

The Claude Code daemon retires an idle --bg session after 8 h unless its 8-char short id is
pinned in pins.json (a JSON array of strings). This helper edits that file safely: it takes the
same directory lock Claude Code uses (pins.json.lock, stale after 5 s) and writes atomically.

Usage:
  session_pin.py add [SHORT] [--why TEXT]     pin SHORT (default: this session); exit 3 at the cap or
                                              when MemAvailable is under 8 GiB (the memory guard)
  session_pin.py remove [SHORT] [--why TEXT]  unpin SHORT (default: this session)
  session_pin.py list                         show pins with live state, idle hours, job name
  session_pin.py sweep [--dry-run]            unpin invalid, gone, not-live, idle (>7 d), and
                                              (never a `blocked` session) `done` (>24 h) pins

Env: SESSION_PIN_CAP (max pins, default 50), CLAUDE_CONFIG_DIR (default ~/.claude), SESSION_PIN_LOG,
SESSION_PIN_LOCK_WAIT (seconds),
SESSION_PIN_MEMINFO (default /proc/meminfo), CLAUDE_BIN (default "claude"),
CLAUDE_JOB_DIR / CLAUDE_CODE_SESSION_ID (own short id).
"""
import argparse
import contextlib
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_CAP = 50  # ~160 MB RSS per idle pinned session; a team sets SESSION_PIN_CAP for its machine
MIN_AVAILABLE_GIB = 8  # memory guard: refuse a new pin when MemAvailable is under this
STALE_LOCK_S = 5.0
IDLE_DAYS = 7
DONE_IDLE_H = 24  # a `done` session idle this long is released (never a `blocked` one)
SHORT_RE = re.compile(r"^[0-9a-f]{8}$")
# pins.log retention: 180 days, never a line cap that cuts history.
LOG_KEEP_DAYS = 180
LOG_TRIM_SLACK_DAYS = 1  # rewrite only when the oldest entry is this much past LOG_KEEP_DAYS
LOG_LOCK_WAIT_S = 1.0  # a writer waits this long for the log lock, then writes without it; well under the 5 s the pins lock goes stale (log() can run inside it)
LOG_HEAD_BYTES = 65536
LOG_MAX_LINES = 750000  # safety net only (about 3x the measured volume of 180 days)
LOG_COUNT_BYTES = LOG_MAX_LINES * 35  # log() writes at least 35 bytes a line, so a smaller file holds fewer


class LockTimeout(Exception):
    pass


def _now():
    return time.time()


def cap():
    """Pin cap from SESSION_PIN_CAP (a positive int); anything else falls back to the default."""
    try:
        n = int(os.environ.get("SESSION_PIN_CAP", ""))
    except ValueError:
        return DEFAULT_CAP
    return n if n > 0 else DEFAULT_CAP


def lock_wait_s():
    return float(os.environ.get("SESSION_PIN_LOCK_WAIT", "10"))


def cfg_dir():
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(env).expanduser() if env else Path("~/.claude").expanduser()


def jobs_dir():
    return cfg_dir() / "jobs"


def pins_file():
    return jobs_dir() / "pins.json"


def lock_dir():
    return jobs_dir() / "pins.json.lock"


def log_file():
    env = os.environ.get("SESSION_PIN_LOG")
    return Path(env) if env else cfg_dir() / "session-pin" / "pins.log"


def meminfo_file():
    return Path(os.environ.get("SESSION_PIN_MEMINFO") or "/proc/meminfo")


def _iso(t=None):
    return datetime.fromtimestamp(_now() if t is None else t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _line_ts(line):
    """Epoch seconds of a log line's leading `YYYY-MM-DDTHH:MM:SSZ`, or None when it has none."""
    if len(line) < 20 or line[10] != "T" or line[19] != "Z":
        return None
    try:
        return datetime.fromisoformat(line[:19] + "+00:00").timestamp()
    except ValueError:
        return None


@contextlib.contextmanager
def log_locked():
    """flock on pins.log.lock, taken BEFORE the log is opened, so a writer reaches the new file after a trim swap.
    A lock that cannot be taken in LOG_LOCK_WAIT_S (or any error) lets the caller go on without it."""
    fh = None
    try:
        p = log_file()
        p.parent.mkdir(parents=True, exist_ok=True)
        fh = open(p.with_name(p.name + ".lock"), "a+")
        deadline = time.monotonic() + LOG_LOCK_WAIT_S
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.02)
    except Exception:  # noqa: BLE001
        pass
    try:
        yield
    finally:
        if fh is not None:
            fh.close()


def _first_dated_ts(p):
    with open(p, "rb") as f:
        head = f.read(LOG_HEAD_BYTES)
    parts = head.split(b"\n")
    if len(head) == LOG_HEAD_BYTES:
        parts = parts[:-1]
    for raw in parts:
        t = _line_ts(raw[:20].decode("utf-8", "replace"))
        if t is not None:
            return t
    return None


def _count_lines(p):
    n = 0
    with open(p, "rb") as f:
        while True:
            chunk = f.read(1 << 20)
            if not chunk:
                return n
            n += chunk.count(b"\n")


def _log_trim_due(p):
    """No lock, no full load: the first dated line is past the limit plus the slack, or (only for a file big enough
    to hold that many lines) the streamed line count is over the ceiling."""
    size = p.stat().st_size
    oldest = _first_dated_ts(p)
    if oldest is not None and _now() - oldest > (LOG_KEEP_DAYS + LOG_TRIM_SLACK_DAYS) * 86400:
        return True
    return size > LOG_COUNT_BYTES and _count_lines(p) > LOG_MAX_LINES


def _trim_log_locked():
    p = log_file()
    before = p.stat()
    lines = p.read_bytes().decode("utf-8", "replace").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    cutoff = _now() - LOG_KEEP_DAYS * 86400
    kept = [l for l in lines if (_line_ts(l) is None or _line_ts(l) >= cutoff)][-LOG_MAX_LINES:]
    if len(kept) == len(lines):
        return
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".pins.log.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write("\n".join(kept) + "\n" if kept else "")
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, before.st_mode & 0o7777)
        after = p.stat()
        if after.st_size != before.st_size or after.st_mtime_ns != before.st_mtime_ns:
            os.unlink(tmp)  # a writer outside the lock appended meanwhile: back off, nothing lost
            return
        os.replace(tmp, p)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def trim_log():
    """Drop entries older than LOG_KEEP_DAYS (an undated line is never dropped) once the oldest is a day past it.
    A call with nothing due reads only the top of the file. Never fails the caller."""
    try:
        if _log_trim_due(log_file()):
            with log_locked():
                _trim_log_locked()
    except FileNotFoundError:
        return
    except Exception as e:  # noqa: BLE001
        print(f"session-pin: warning: log trim failed: {type(e).__name__}", file=sys.stderr)


def log(msg):
    # A log failure must never fail the command.
    try:
        p = log_file()
        p.parent.mkdir(parents=True, exist_ok=True)
        with log_locked(), open(p, "a") as f:
            f.write(f"{_iso()} session-pin: {msg}\n")
    except Exception as e:  # noqa: BLE001
        print(f"session-pin: warning: log write failed: {e}", file=sys.stderr)


@contextlib.contextmanager
def locked():
    """mkdir lock matching proper-lockfile; only held around pins.json read-modify-write."""
    ld = str(lock_dir())
    jobs_dir().mkdir(parents=True, exist_ok=True)  # the CLI makes the parent first too
    deadline = time.monotonic() + lock_wait_s()
    while True:
        try:
            os.mkdir(ld)
            break
        except FileExistsError:
            try:
                st = os.stat(ld)
            except FileNotFoundError:
                continue
            if time.time() - st.st_mtime > STALE_LOCK_S:
                with contextlib.suppress(OSError):
                    os.rmdir(ld)
                continue
            if time.monotonic() >= deadline:
                raise LockTimeout(f"could not lock {ld}")
            time.sleep(0.05)
    try:
        yield
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.rmdir(ld)


def read_pins():
    p = pins_file()
    try:
        raw = p.read_text()
    except FileNotFoundError:
        return []
    try:
        data = json.loads(raw)
        if not isinstance(data, list):
            raise ValueError("not a list")
    except ValueError as e:
        stamp = datetime.fromtimestamp(_now(), timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        bad = p.with_name(f"pins.json.corrupt-{stamp}")
        log(f"WARN pins.json unreadable ({e}); copied to {bad.name}, treating as empty")
        with contextlib.suppress(OSError):
            shutil.copy2(p, bad)
        return []
    out = []
    for x in data:
        if isinstance(x, str) and x not in out:
            out.append(x)
    return out


def write_pins(pins):
    d = jobs_dir()
    d.mkdir(parents=True, exist_ok=True)
    target = pins_file()
    fd, tmp = tempfile.mkstemp(dir=str(d), prefix=".pins.json.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(pins, indent=2))
            f.flush()
            os.fsync(f.fileno())
        try:
            mode = os.stat(target).st_mode & 0o7777
        except FileNotFoundError:
            um = os.umask(0)
            os.umask(um)
            mode = 0o666 & ~um
        os.chmod(tmp, mode)
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def own_short():
    jd = os.environ.get("CLAUDE_JOB_DIR")
    if jd:
        b = os.path.basename(jd.rstrip("/"))
        if SHORT_RE.match(b):
            return b
    sid = os.environ.get("CLAUDE_CODE_SESSION_ID", "")[:8]
    if SHORT_RE.match(sid):
        return sid
    return None


def resolve_short(arg):
    short = arg or own_short()
    if not short:
        print("session-pin: cannot tell this session's short id; pass it", file=sys.stderr)
    return short


def read_state(short):
    try:
        return json.loads((jobs_dir() / short / "state.json").read_text())
    except (OSError, ValueError):
        return None


def _agents(all_rows):
    cmd = [os.environ.get("CLAUDE_BIN") or "claude", "agents", "--json"] + (["--all"] if all_rows else [])
    r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=90)
    if r.returncode != 0:
        raise ValueError(f"rc {r.returncode}")
    rows = json.loads(r.stdout)
    if not isinstance(rows, list):
        raise ValueError("not a list")
    return [row for row in rows if isinstance(row, dict) and "id" in row]


def get_listing():
    """Return {id: live?} for every job `claude agents --json --all` lists, or None when unknown.

    Same online rule as resume-pickup's online_uuids(): live when a row in either listing has a pid
    (0 counts: a spawning row) or shows `working` (the daemon may be spawning it)."""
    try:
        every, active = _agents(True), _agents(False)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    live = {}
    for row in every:
        live.setdefault(row["id"], False)
    for row in every + active:
        if is_live(row):
            live[row["id"]] = True
    # No live row at all means the daemon is down (e.g. after a reboot), not that every session ended.
    if not any(live.values()):
        return None
    return live


def idle_seconds(short):
    d = jobs_dir() / short
    paths = [d / "state.json", d / "timeline.jsonl"]
    st = read_state(short)
    if isinstance(st, dict) and st.get("linkScanPath"):
        paths.append(Path(str(st["linkScanPath"])))
    mt = []
    for p in paths:
        with contextlib.suppress(OSError):
            mt.append(os.stat(p).st_mtime)
    return _now() - max(mt) if mt else None


def job_name(short):
    st = read_state(short)
    if isinstance(st, dict) and st.get("name"):
        return str(st["name"])
    return "(no job)"


def is_live(row):
    return row.get("pid") is not None or row.get("state") == "working"


def mem_available_gib():
    """MemAvailable in GiB, or None when the meminfo file cannot be read or has no such line."""
    try:
        for line in meminfo_file().read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / (1024 * 1024)
    except (OSError, ValueError, IndexError):
        return None
    return None


def cmd_add(a):
    short = resolve_short(a.short)
    if not short:
        return 1
    if not SHORT_RE.match(short):
        print(f"session-pin: invalid short id {short!r}", file=sys.stderr)
        return 1
    if not (jobs_dir() / short / "state.json").exists():
        print(f"session-pin: no job {short}", file=sys.stderr)
        return 1
    with locked():
        pins = read_pins()
        if short in pins:
            print(f"pin: {short} already pinned ({len(pins)}/{cap()})")
            return 0
        if len(pins) >= cap():
            msg = f"WARN REFUSED add {short}: cap {cap()} reached"
            log(msg)
            print(f"pin: {msg}\ncurrent pins: {' '.join(pins)}", file=sys.stderr)
            return 3
        avail = mem_available_gib()
        if avail is None:
            log(f"WARN add {short}: MemAvailable unreadable in {meminfo_file()}; memory guard skipped")
        elif avail < MIN_AVAILABLE_GIB:
            msg = (f"WARN REFUSED add {short}: memory guard, MemAvailable {avail:.1f} GiB "
                   f"under {MIN_AVAILABLE_GIB} GiB")
            log(msg)
            print(f"pin: {msg}", file=sys.stderr)
            return 3
        pins.append(short)
        write_pins(pins)
    log(f"add {short} ({len(pins)}/{cap()}) why={a.why}")
    print(f"pin: added {short} ({len(pins)}/{cap()})")
    return 0


def cmd_remove(a):
    short = resolve_short(a.short)
    if not short:
        return 1
    with locked():
        pins = read_pins()
        if short not in pins:
            print(f"pin: {short} not pinned")
            return 0
        pins.remove(short)
        write_pins(pins)
    log(f"remove {short} ({len(pins)}/{cap()}) why={a.why}")
    print(f"pin: removed {short} ({len(pins)}/{cap()})")
    return 0


def cmd_list(_a):
    listing = get_listing()
    for short in read_pins():
        if listing is None:
            live = "unknown"
        elif short in listing:
            live = "live" if listing[short] else "not-live"
        else:
            live = "unknown"
        idle = idle_seconds(short)
        idle_s = f"{idle / 3600:.1f}h" if idle is not None else "-"
        print(f"{short}  {live}  idle {idle_s}  {job_name(short)}")
    return 0


def early_state(short):
    """The job's `state` when an earlier-release rule may apply to it, else None: never a session waiting
    on the user (`blocked`) or one whose state cannot be read."""
    st = read_state(short)
    state = st.get("state") if isinstance(st, dict) else None
    if not isinstance(state, str) or not state or state == "blocked":
        return None
    return state


def idle_over(short, seconds):
    idle = idle_seconds(short)
    return idle is not None and idle > seconds


def sweep_reason(short, listing):
    if not SHORT_RE.match(short):
        return "invalid"
    if not (jobs_dir() / short / "state.json").exists():
        return "gone"
    if listing is not None and listing.get(short) is False:
        return "not-live"
    if idle_over(short, IDLE_DAYS * 86400):
        return "idle-7d"
    state = early_state(short)
    if state is None:
        return None
    if state == "done" and idle_over(short, DONE_IDLE_H * 3600):
        return "done-24h"
    return None


def pid_alive(pid):
    """True when a process with this pid runs. /proc where there is one; macOS has none, so signal 0
    there (never on Windows, where os.kill(pid, 0) is not a harmless probe)."""
    if os.name != "posix" or os.path.isdir("/proc/self"):
        return os.path.exists(f"/proc/{pid}")  # /proc/self exists too
    try:
        n = int(pid)
        if n <= 0:
            return False
        os.kill(n, 0)
    except PermissionError:
        return True  # it runs, as another user
    except (OSError, OverflowError, ValueError):
        return False
    return True


def live_at_apply(short):
    """Fresh local liveness: a sessions/*.json file whose pid is alive and whose sessionId is this job's
    (state.json `sessionId`, else an id starting with the short). Read at apply time because the listing is
    older than the sweep's reads, and a recovery wake can make a session live in between."""
    st = read_state(short)
    sid = st.get("sessionId") if isinstance(st, dict) else None
    for f in (cfg_dir() / "sessions").glob("*.json"):
        try:
            d = json.loads(f.read_text())
            pid, cur = d.get("pid"), d.get("sessionId")
            if not (isinstance(cur, str) and (cur == sid or cur.startswith(short))):
                continue
            if isinstance(pid, int) and pid > 0 and pid_alive(pid):
                return True
        except (OSError, ValueError, AttributeError):
            continue
    return False


def still_due(short, reason):
    """Re-check the local facts under the lock: while the sweep ran, the session may have turned
    `blocked` (waiting on the user) or become active again."""
    if reason == "idle-7d":
        return idle_over(short, IDLE_DAYS * 86400)
    if reason == "done-24h":
        return early_state(short) == "done" and idle_over(short, DONE_IDLE_H * 3600)
    if reason == "not-live":
        return not live_at_apply(short)
    return True


def cmd_sweep(a):
    tag = "dry-run " if a.dry_run else ""  # the digest reads only a real sweep's start/done lines
    log(f"{tag}sweep start {_iso()}")
    listing = get_listing()
    counts = {"gone": 0, "not-live": 0, "idle-7d": 0, "done-24h": 0, "invalid": 0}
    prefix = "would " if a.dry_run else ""
    with locked():
        snapshot = read_pins()
    due = {}
    for short in snapshot:
        reason = sweep_reason(short, listing)
        if reason is not None:
            due[short] = reason
    with locked():
        pins = read_pins()
        unpin = {s: r for s, r in due.items() if s in pins and still_due(s, r)}
        kept = [p for p in pins if p not in unpin]
        if len(kept) != len(pins) and not a.dry_run:
            write_pins(kept)
    for short, reason in due.items():
        if short in unpin:
            counts[reason] += 1
            log(f"{prefix}unpin {short} reason={reason} name={job_name(short)}")
        elif short in pins and reason == "not-live":
            log(f"keep {short} reason=live-at-apply name={job_name(short)}")
        elif short in pins:
            log(f"keep {short}: no longer {reason} at apply time name={job_name(short)}")
    u = sum(counts.values())
    n = len(kept) if not a.dry_run else len(pins)
    line = (f"sweep done, kept {len(kept)}, unpinned {u} (gone {counts['gone']}, "
            f"not-live {counts['not-live']}, idle-7d {counts['idle-7d']}, "
            f"done-24h {counts['done-24h']}, invalid {counts['invalid']}), "
            f"live-check {'ok' if listing is not None else 'unknown'}, {n}/{cap()} pinned")
    if a.dry_run:
        line += " (dry run)"
    log(tag + line)
    print(line)
    return 0


def build_parser():
    ap = argparse.ArgumentParser(prog="session_pin.py", description="Manage Claude Code session pins.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("add", "remove"):
        p = sub.add_parser(name)
        p.add_argument("short", nargs="?")
        p.add_argument("--why", default="")
    sub.add_parser("list")
    sw = sub.add_parser("sweep")
    sw.add_argument("--dry-run", action="store_true")
    return ap


def main(argv=None):
    a = build_parser().parse_args(argv)
    fn = {"add": cmd_add, "remove": cmd_remove, "list": cmd_list, "sweep": cmd_sweep}[a.cmd]
    try:
        return fn(a)
    except LockTimeout as e:
        print(f"session-pin: {e}", file=sys.stderr)
        return 1
    except Exception as e:  # noqa: BLE001
        print(f"session-pin: unexpected error: {e}", file=sys.stderr)
        return 1
    finally:
        trim_log()  # once per command, after the pins lock is released: log() runs inside that 5 s-stale lock


if __name__ == "__main__":
    sys.exit(main())
