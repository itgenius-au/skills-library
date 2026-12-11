#!/usr/bin/env python3
"""Sweep idle Claude scratch folders and old /tmp items on the shared VM, run by hand.

Default is a dry run. It deletes only with --execute. Run it as root:
    sudo -n python3 -I /path/to/tmp_sweep.py --list > plan.jsonl
    sudo -n python3 -I /path/to/tmp_sweep.py --execute --max-items N --max-gb G

Sweeps:
    <root>/claude-<uid>/<project>/<session>  idle 3 days
    every other top-level item in <root>     idle 7 days

Keeps:
    anything a live process names (cwd, program, loaded files, open files, command
    line, environment), read again just before each delete;
    anything holding a Unix socket file;
    anything with one entry changed inside the idle window, by content or by metadata,
    so a tree just unpacked with old timestamps counts as new;
    anything holding a .git entry, because it can hold unpushed work;
    anything it cannot read in full, or on another filesystem;
    any top-level symlink: it frees no disk, and a process that uses it shows only the target;
    system items (.X11-unix, tmux-*, systemd-private-* and others in KEEP_*).

An --execute run writes a manifest: one line per planned item, then one line per result.

Exit codes:
    0  dry run finished, or every planned item was handled
    1  ABORT: a check failed or the plan is over a limit. Nothing was deleted
    2  usage error. Nothing was deleted
    3  ran, but some deletes failed or the run was interrupted. Deletion may be partial
"""
import argparse
import datetime
import functools
import json
import os
import re
import shutil
import signal
import stat
import sys
import time

KEEP_NAMES = {".X11-unix", ".XIM-unix", ".ICE-unix", ".font-unix", ".git", "snap-private-tmp"}
KEEP_PREFIXES = ("systemd-private-", "tmux-")
SESSION_ROOT = re.compile(r"^claude-\d+$")
SESSION_DAYS = 3
OTHER_DAYS = 7
MANIFEST_KEEP_DAYS = 90
DEFAULT_LOG_DIR = "/var/log/claude-vm-tmp-sweep"
MOUNTINFO_PATH = "/proc/self/mountinfo"
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
USE_CTIME = True  # main() turns this off for a fixture root: a test cannot backdate ctime


class Abort(Exception):
    """A check failed, so no path can be judged safely."""


def say(message, stream=None):
    """Print a report line. A dead terminal must not stop a run or change its exit code."""
    try:
        print(message, file=stream or sys.stdout, flush=True)
    except (OSError, ValueError):
        pass


# Cleared on each read of the processes, so a symlink changed between reads is seen.
real_path = functools.lru_cache(maxsize=None)(os.path.realpath)


def read_tokens(path):
    try:
        with open(path, "rb") as fh:
            return fh.read().decode("utf-8", "surrogateescape").split("\0")
    except OSError:
        return []


def process_paths(pid):
    """Return (paths this process names, whether its cwd and command line were readable)."""
    base = f"/proc/{pid}"
    parts = []
    try:
        cwd = os.readlink(f"{base}/cwd")
        parts.append(cwd)
    except OSError:
        cwd = None
    try:
        parts.append(os.readlink(f"{base}/exe"))
    except OSError:
        pass
    try:
        for fd in os.listdir(f"{base}/fd"):
            try:
                parts.append(os.readlink(f"{base}/fd/{fd}"))
            except OSError:
                pass
    except OSError:
        pass
    try:
        with open(f"{base}/maps", encoding="utf-8", errors="surrogateescape") as fh:
            for line in fh:
                fields = line.rstrip("\n").split(None, 5)
                if len(fields) == 6:
                    parts.append(fields[5])
    except OSError:
        pass
    cmdline = read_tokens(f"{base}/cmdline")
    environ = read_tokens(f"{base}/environ")
    parts.extend(cmdline)
    parts.extend(environ)
    # A path can name an item by a relative path, a symlink or "..", so also keep where it really
    # points: job.py, a/job.py, /tmp/link/job.py, /tmp/a/../b, --conf=a/c, KEY=/tmp/link.
    for token in cmdline:
        value = token.partition("=")[2] if token.startswith("-") and "=" in token else token
        if value.startswith("/") or (cwd and value and not value.startswith("-")):
            parts.append(real_path(os.path.join(cwd or "/", value)))
    for token in environ:
        value = token.partition("=")[2]
        if value.startswith("/"):
            parts.append(real_path(value))
    return parts, bool(cwd and any(cmdline))


def live_references():
    """Return every path-like string that a live process or Unix socket names, as one text."""
    real_path.cache_clear()
    parts = []
    saw_self = False
    me = str(os.getpid())
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        found, readable = process_paths(name)
        parts.extend(found)
        if name == me:
            saw_self = readable
    if not saw_self:
        raise Abort("this process could not read its own /proc entry")
    parts.extend(socket_paths())
    return "\n".join(p for p in parts if "/" in p)


def socket_paths():
    """Return the path of every Unix socket on the machine."""
    try:
        with open("/proc/net/unix", encoding="utf-8", errors="surrogateescape") as fh:
            lines = fh.read().splitlines()[1:]
    except OSError as exc:
        raise Abort(f"cannot read /proc/net/unix: {exc}") from exc
    return [f[7] for f in (line.split(None, 7) for line in lines) if len(f) == 8]


def _decode_mountinfo_path(raw):
    # /proc/self/mountinfo escapes space, tab, newline, backslash as \040, \011, \012, \134.
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), raw)


def mount_points():
    """Return every mount point listed in /proc/self/mountinfo (raw and resolved)."""
    try:
        with open(MOUNTINFO_PATH, encoding="utf-8", errors="surrogateescape") as fh:
            lines = fh.read().splitlines()
    except OSError as exc:
        raise Abort(f"cannot read {MOUNTINFO_PATH}: {exc}") from exc
    mounts = []
    for line in lines:
        fields = line.split()
        if len(fields) >= 5:
            mp = _decode_mountinfo_path(fields[4])
            mounts.append(os.path.normpath(mp))
            mounts.append(real_path(mp))
    return mounts


def has_mount_at_or_under(path, mounts):
    """True if path is a mount point or contains a mount point beneath it."""
    norm = os.path.normpath(path)
    real = real_path(path)
    for base in (norm, real):
        prefix = "/" if base == "/" else base + "/"
        for mp in mounts:
            if mp == base or mp.startswith(prefix):
                return True
    return False


def is_fresh(st, cutoff):
    return st.st_mtime >= cutoff or (USE_CTIME and st.st_ctime >= cutoff)


def scan(path, cutoff, device):
    """Return (bytes, keep, has_git). keep is true when it changed recently or cannot be judged."""
    try:
        st = os.lstat(path)
    except OSError:
        return 0, True, False
    if st.st_dev != device or is_fresh(st, cutoff) or stat.S_ISSOCK(st.st_mode):
        return 0, True, False
    total = st.st_blocks * 512
    if not stat.S_ISDIR(st.st_mode):
        return total, False, False
    errors = []
    has_git = False
    for dirpath, dirnames, filenames in os.walk(path, onerror=errors.append):
        for name in dirnames + filenames:
            try:
                entry = os.lstat(os.path.join(dirpath, name))
            except OSError:
                return 0, True, False
            # uv puts an empty .git file in its caches. A worktree's .git file is never empty.
            has_git = has_git or (name == ".git" and (stat.S_ISDIR(entry.st_mode) or entry.st_size > 0))
            if entry.st_dev != device or is_fresh(entry, cutoff) or stat.S_ISSOCK(entry.st_mode):
                return 0, True, False
            total += entry.st_blocks * 512
    return (0, True, False) if errors else (total, False, has_git)


def listdir_or_empty(path):
    """A session can remove its own folder during a scan. That must not stop the run."""
    try:
        return sorted(os.listdir(path))
    except OSError:
        return []


def candidates(root):
    """Yield (path, kind) for every item the sweep may consider."""
    for name in sorted(os.listdir(root)):
        path = os.path.join(root, name)
        if os.path.islink(path):
            continue
        if SESSION_ROOT.match(name) and os.path.isdir(path):
            # A checkout at either upper level is judged whole, so it is kept for its .git entry.
            if os.path.lexists(os.path.join(path, ".git")):
                yield path, "session"
                continue
            for project in listdir_or_empty(path):
                project_path = os.path.join(path, project)
                if os.path.islink(project_path) or not os.path.isdir(project_path):
                    continue
                if os.path.lexists(os.path.join(project_path, ".git")):
                    yield project_path, "session"
                    continue
                for session in listdir_or_empty(project_path):
                    session_path = os.path.join(project_path, session)
                    if os.path.isdir(session_path) and not os.path.islink(session_path):
                        yield session_path, "session"
        elif name not in KEEP_NAMES and not name.startswith(KEEP_PREFIXES):
            yield path, "other"


def build_plan(root, device, references, mounts=None):
    now = time.time()
    mounts = mount_points() if mounts is None else mounts
    plan, kept, git_kept = [], {"session": 0, "other": 0}, []
    for path, kind in candidates(root):
        days = SESSION_DAYS if kind == "session" else OTHER_DAYS
        size, keep, has_git = scan(path, now - days * 86400, device)
        if keep or has_mount_at_or_under(path, mounts) or path in references:
            kept[kind] += 1
        elif has_git:
            git_kept.append({"path": path, "bytes": size})
        else:
            plan.append({"path": path, "bytes": size, "kind": kind, "days": days})
    return plan, kept, git_kept


def write_manifest(log_dir, plan):
    os.makedirs(log_dir, mode=0o750, exist_ok=True)
    cutoff = time.time() - MANIFEST_KEEP_DAYS * 86400
    for name in os.listdir(log_dir):
        old = os.path.join(log_dir, name)
        try:
            if name.endswith(".jsonl") and os.path.getmtime(old) < cutoff:
                os.remove(old)
        except OSError:
            pass
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    manifest = os.path.join(log_dir, f"{stamp}.jsonl")
    fd = os.open(manifest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
    try:
        with os.fdopen(fd, "w") as fh:
            for item in plan:
                fh.write(json.dumps(item) + "\n")
    except OSError:
        try:
            os.unlink(manifest)
        except OSError:
            pass
        raise
    return manifest


def remove(root, path):
    """Delete path under root, refusing any symlink on the way down from root."""
    parts = os.path.relpath(path, root).split(os.sep)
    fd = os.open(root, DIR_FLAGS)
    try:
        for part in parts[:-1]:
            child = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        if stat.S_ISDIR(os.stat(parts[-1], dir_fd=fd, follow_symlinks=False).st_mode):
            shutil.rmtree(parts[-1], dir_fd=fd)
        else:
            os.unlink(parts[-1], dir_fd=fd)
    finally:
        os.close(fd)


class Recorder:
    """Append result lines to the manifest. A failed write clears ok, and the run then stops."""

    def __init__(self, fh=None):
        self.fh = fh
        self.ok = True

    def __call__(self, line):
        if self.fh is None:
            return
        try:
            self.fh.write(json.dumps(line) + "\n")
        except (OSError, ValueError) as exc:
            if self.ok:
                say(f"WARNING: cannot add results to the manifest: {exc}")
            self.ok = False


def run_deletes(root, plan, device, record=None):
    """Delete the plan. Return (deleted, kept, failed, bytes freed)."""
    record = record or Recorder()
    now = time.time()
    done = skipped = failed = freed = 0
    for item in plan:
        path = item["path"]
        if not record.ok:
            failed += 1
            say(f"STOPPED before {path}: the manifest cannot record results. Later items were not touched.")
            break
        try:
            # Read the processes and mountinfo first: the file check must be last before delete.
            references = live_references()
            mounts = mount_points()
            _, keep, has_git = scan(path, now - item["days"] * 86400, device)
            if keep or has_git or has_mount_at_or_under(path, mounts) or path in references:
                skipped += 1
                record({"path": path, "result": "kept"})
                continue
            remove(root, path)
            done += 1
            freed += item["bytes"]
            record({"path": path, "result": "deleted"})
        except OSError as exc:
            failed += 1
            say(f"FAILED {path}: {exc}")
            record({"path": path, "result": "failed", "error": str(exc)})
        except (Abort, KeyboardInterrupt) as exc:
            failed += 1
            say(f"INTERRUPTED at {path}: {exc!r}. It may be partly deleted; later items were not touched.")
            record({"path": path, "result": "interrupted", "error": repr(exc)})
            break
    return done, skipped, failed, freed


def interrupted(signum, frame):
    raise KeyboardInterrupt(f"signal {signum}")


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--execute", action="store_true", help="delete; without it this is a dry run")
    p.add_argument("--list", action="store_true", help="dry run: print every planned item to stdout as JSON lines, and the report to stderr")
    p.add_argument("--root", default="/tmp", help="folder to sweep; anything but /tmp is for tests")
    p.add_argument("--log-dir", default=DEFAULT_LOG_DIR, help="folder for the manifests")
    p.add_argument("--max-gb", type=float, default=80, help="--execute aborts above this planned size")
    p.add_argument("--max-items", type=int, default=60000, help="--execute aborts above this planned count")
    return p.parse_args()


def main():
    global USE_CTIME
    args = parse_args()
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.stderr.reconfigure(errors="backslashreplace")
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    root = os.path.abspath(args.root)
    USE_CTIME = root == "/tmp"
    usage = None
    if root == "/" or not os.path.isdir(root) or os.path.islink(root):
        usage = f"--root must be a real folder and not /: {root}"
    elif root == "/tmp" and os.geteuid() != 0:
        usage = "run as root, or it cannot see every process"
    elif args.execute and args.list:
        usage = "--list is for a dry run; do not pass it with --execute"
    elif sys.version_info < (3, 11):
        usage = "needs Python 3.11 or newer, for a symlink-safe delete"
    if usage:
        say(f"USAGE: {usage}")
        return 2
    report = sys.stderr if args.list else sys.stdout
    try:
        device = os.lstat(root).st_dev
        plan, kept, git_kept = build_plan(root, device, live_references())
    except (Abort, OSError, KeyboardInterrupt) as exc:
        say(f"ABORT: {exc!r}. Nothing deleted.", report)
        return 1
    for kind in ("session", "other"):
        items = [i for i in plan if i["kind"] == kind]
        size = sum(i["bytes"] for i in items)
        say(f"{kind}: plan {len(items)} items, {size / 1048576:.0f} MB; kept {kept[kind]}", report)
    if git_kept:
        size = sum(i["bytes"] for i in git_kept)
        say(f"kept because they hold a .git entry: {len(git_kept)} items, {size / 1048576:.0f} MB", report)
        for item in sorted(git_kept, key=lambda i: -i["bytes"]):
            say(f"  {item['bytes'] / 1048576:8.0f} MB  {item['path']}", report)
    total = sum(i["bytes"] for i in plan)
    over = len(plan) > args.max_items or total > args.max_gb * 1073741824
    say(f"plan total: {len(plan)} items, {total / 1073741824:.1f} GB "
        f"(limits: {args.max_items} items, {args.max_gb:g} GB)", report)
    say("largest:", report)
    for item in sorted(plan, key=lambda i: -i["bytes"])[:15]:
        say(f"  {item['bytes'] / 1048576:8.0f} MB  {item['path']}", report)
    if args.list:
        try:
            for item in plan:
                sys.stdout.write(json.dumps(item) + "\n")
            sys.stdout.flush()
        except OSError as exc:
            say(f"ABORT: cannot write the list: {exc}. Nothing deleted.", report)
            return 1
    if not args.execute:
        if over:
            say("over a limit: --execute with these limits would abort", report)
        say("dry run: nothing deleted", report)
        return 0
    if over:
        say("ABORT: the plan is over a limit. Nothing deleted. Ask the owner before you raise it.")
        return 1
    try:
        manifest = write_manifest(args.log_dir, plan)
        record = Recorder(open(manifest, "a", buffering=1))
    except OSError as exc:
        say(f"ABORT: cannot write the manifest: {exc}. Nothing deleted.")
        return 1
    say(f"manifest: {manifest}")
    done, skipped, failed, freed = run_deletes(root, plan, device, record)
    summary = {"deleted": done, "kept": skipped, "failed": failed, "gb_freed": round(freed / 1073741824, 1)}
    record({"summary": summary})
    say(f"deleted {done} ({freed / 1073741824:.1f} GB), kept {skipped} that changed since "
        f"planning, failed {failed}")
    return 3 if failed or not record.ok else 0


if __name__ == "__main__":
    code = main()
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except OSError:
        pass
    os._exit(code)
