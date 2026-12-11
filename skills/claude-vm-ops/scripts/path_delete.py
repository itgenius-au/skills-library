#!/usr/bin/env python3
"""Delete an owner-approved list of exact paths on the shared VM ("quick wins"), run by hand.

Default is a dry run. It deletes only with --execute. Run it as root:
    sudo -n python3 -I /path/to/path_delete.py --paths approved.txt --control <live path>
    sudo -n python3 -I /path/to/path_delete.py --paths approved.txt --control <live path> --execute

The paths file holds one absolute path per line. Blank lines and lines starting with "#" are
skipped. A line "rebuildable: <path>" marks a cache that rebuilds itself (for example
~/.npm/_cacache or ~/.cache/pip): it skips the age test, and every other check still runs.

--control names a path a live process is known to use (for example your own session's
working folder). The run aborts unless the process check reports a live process for it, so
"no live process names it" below is a real result and not a broken check.

Before each delete (dry run too) it checks again, and keeps the path when any check fails:
    it exists, is not a symlink, and is its own canonical path;
    it is not /, a top-level folder, a home folder, or under a system folder;
    no live process names it or anything under it (cwd, root, program, open files,
    mapped files, command line, environment);
    no mount point is at or under it, and nothing under it is on another filesystem;
    nothing under it changed (mtime or ctime) within --min-idle-days (default 7),
    unless the line is marked rebuildable.

An --execute run writes a manifest under /var/log/claude-vm-tmp-sweep/ before the first
delete, then one result line per path with the change in used disk space (df) it made.

Exit codes:
    0  dry run finished, or every path was handled (deleted, gone or kept)
    1  ABORT: the positive control or another check failed. Nothing was deleted
    2  usage error. Nothing was deleted
    3  ran, but some deletes failed or the run was interrupted. Deletion may be partial
       (a dry run exits 3 too when the check of a path failed or was interrupted)
"""
import argparse
import datetime
import errno
import json
import os
import signal
import stat
import sys
import time

DEFAULT_LOG_DIR = "/var/log/claude-vm-tmp-sweep"
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
SYSTEM_PREFIXES = ("/proc", "/sys", "/dev", "/run", "/boot", "/etc", "/usr", "/bin", "/sbin",
                   "/lib", "/lib32", "/lib64", "/libx32", "/snap", "/var/lib", "/var/log")
USE_CTIME = True  # tests turn this off: a test cannot backdate ctime
GONE = (errno.ENOENT, errno.ESRCH)  # the process or fd went away: not a failed read


class Abort(Exception):
    """A check failed, so no path can be judged safely."""


def say(message, stream=None):
    try:
        print(message, file=stream or sys.stdout, flush=True)
    except (OSError, ValueError):
        pass


def under(path, prefix):
    return path == prefix or path.startswith(prefix.rstrip("/") + "/")


# --- checks ------------------------------------------------------------------


def ancestors():
    """Pids of this process's parent chain (sudo, the shell). Their command lines and environments
    name this script's own arguments, so only their links (cwd, root, program, open files) and
    mapped files count."""
    chain, pid = set(), os.getppid()
    while pid > 1 and pid not in chain:
        chain.add(pid)
        try:
            with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as fh:
                pid = int(fh.read().rsplit(")", 1)[1].split()[1])
        except (OSError, IndexError, ValueError):
            break
    return {str(p) for p in chain}


def _process_gone(path):
    """True when path is under /proc/<pid>/ and that process no longer exists."""
    parts = path.split("/")
    return len(parts) > 2 and parts[1] == "proc" and parts[2].isdigit() and not os.path.exists(f"/proc/{parts[2]}")


def rmtree_one_device(dir_fd, name, device):
    """Remove name (a folder) under dir_fd without following symlinks and without entering a
    folder on another device, so a mount added after the checks is never emptied."""
    fd = os.open(name, DIR_FLAGS, dir_fd=dir_fd)
    try:
        if os.fstat(fd).st_dev != device:
            raise OSError(errno.EXDEV, "another filesystem is mounted here", name)
        for entry in list(os.scandir(fd)):
            st = os.lstat(entry.name, dir_fd=fd)
            if stat.S_ISDIR(st.st_mode):
                rmtree_one_device(fd, entry.name, device)
            else:
                os.unlink(entry.name, dir_fd=fd)
    finally:
        os.close(fd)
    os.rmdir(name, dir_fd=dir_fd)


def _failed(path, exc, strict):
    # A process reaped during the read can give EACCES: only a process still there counts.
    if exc.errno not in GONE and strict and not _process_gone(path):
        raise Abort(f"cannot read {path}: {exc}") from exc


def live_pids(path, strict=None):
    """Return the pids of live processes that name path or anything under it.

    As root (strict) a failed read of a live process aborts: a process that cannot be read
    must not count as one that does not name the path."""
    strict = os.geteuid() == 0 if strict is None else strict
    me = str(os.getpid())
    parents = ancestors()
    needle = path.encode("utf-8", "surrogateescape")
    hits = set()
    saw_proc = False
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        saw_proc = True
        if pid == me:
            continue
        base = f"/proc/{pid}"
        found = False
        links = [f"{base}/{link}" for link in ("cwd", "root", "exe")]
        try:
            links += [f"{base}/fd/{fd}" for fd in os.listdir(f"{base}/fd")]
        except OSError as exc:
            _failed(f"{base}/fd", exc, strict)
        for link in links:
            try:
                if under(os.readlink(link), path):
                    found = True
                    break
            except OSError as exc:
                _failed(link, exc, strict)
        texts = ("maps",) if pid in parents else ("maps", "cmdline", "environ")
        if not found:
            for name in texts:
                try:
                    with open(f"{base}/{name}", "rb") as fh:
                        if needle in fh.read():
                            found = True
                            break
                except OSError as exc:
                    _failed(f"{base}/{name}", exc, strict)
        if found:
            hits.add(int(pid))
    if not saw_proc:
        raise Abort("cannot list any process in /proc")
    return sorted(hits)


def mount_points():
    try:
        with open("/proc/self/mountinfo", encoding="utf-8", errors="surrogateescape") as fh:
            lines = fh.read().splitlines()
    except OSError as exc:
        raise Abort(f"cannot read /proc/self/mountinfo: {exc}") from exc
    points = []
    for line in lines:
        fields = line.split()
        if len(fields) > 4:
            points.append(fields[4].replace("\\040", " ").replace("\\011", "\t").replace("\\134", "\\"))
    return points


def walk_tree(path):
    """Return (bytes, newest change time, ok). ok is False when it cannot be read in full,
    or an entry is on another filesystem."""
    st = os.lstat(path)
    device = st.st_dev
    newest = max(st.st_mtime, st.st_ctime) if USE_CTIME else st.st_mtime
    total = st.st_blocks * 512
    if not stat.S_ISDIR(st.st_mode):
        return total, newest, True
    errors = []
    for dirpath, dirnames, filenames in os.walk(path, onerror=errors.append):
        for name in dirnames + filenames:
            try:
                entry = os.lstat(os.path.join(dirpath, name))
            except OSError:
                return total, newest, False
            if entry.st_dev != device:
                return total, newest, False
            newest = max(newest, entry.st_mtime, entry.st_ctime if USE_CTIME else 0)
            total += entry.st_blocks * 512
    return total, newest, not errors


def protected(path):
    """Return why path may never be deleted by this script, or None."""
    parts = [p for p in path.split("/") if p]
    if len(parts) < 2:
        return "a top-level folder or /"
    if len(parts) == 2 and parts[0] == "home":
        return "a home folder"
    if path in ("/root", "/var/tmp"):
        return "a system folder"
    for prefix in SYSTEM_PREFIXES:
        if under(path, prefix):
            return f"under {prefix}"
    return None


def check(path, rebuildable, min_idle_days, now, mounts):
    """Return (reason to keep or None, bytes, pids)."""
    if not os.path.lexists(path):
        return "gone", 0, []
    if os.path.islink(path) or os.path.realpath(path) != path:
        return "kept: symlink or not canonical", 0, []
    why = protected(path)
    if why:
        return f"kept: {why}", 0, []
    if any(under(m, path) for m in mounts):
        return "kept: a mount point is at or under it", 0, []
    try:
        size, newest, ok = walk_tree(path)
    except OSError as exc:
        return f"kept: cannot read it ({exc})", 0, []
    if not ok:
        return "kept: cannot read it in full, or it crosses filesystems", size, []
    if not rebuildable and min_idle_days > 0:
        idle = (now - newest) / 86400
        if idle < min_idle_days:
            return f"kept: changed {idle:.1f} days ago", size, []
    # Read the processes last, so the file checks cannot go stale behind it.
    pids = live_pids(path)
    if pids:
        return "kept: a live process names it", size, pids
    return None, size, []


def used_bytes(path="/"):
    s = os.statvfs(path)
    return (s.f_blocks - s.f_bfree) * s.f_frsize


def remove(path):
    """Delete path, refusing any symlink on the way down from /."""
    parts = [p for p in path.split("/") if p]
    fd = os.open("/", DIR_FLAGS)
    try:
        for part in parts[:-1]:
            child = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        st = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False)
        if stat.S_ISDIR(st.st_mode):
            if st.st_dev != os.fstat(fd).st_dev:
                raise OSError(errno.EXDEV, "the path is a mount point", path)
            rmtree_one_device(fd, parts[-1], st.st_dev)
        else:
            os.unlink(parts[-1], dir_fd=fd)
    finally:
        os.close(fd)


# --- input and manifest --------------------------------------------------------


def read_paths(file_name):
    """Return [(path, rebuildable)]. Raise ValueError on a bad line."""
    rows, seen = [], set()
    with open(file_name, encoding="utf-8") as fh:
        for n, raw in enumerate(fh, 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            rebuildable = line.startswith("rebuildable:")
            if rebuildable:
                line = line[len("rebuildable:"):].strip()
            if not line.startswith("/") or line != os.path.normpath(line) or "\0" in line:
                raise ValueError(f"line {n}: not a clean absolute path: {line!r}")
            if line in seen:
                raise ValueError(f"line {n}: listed twice: {line}")
            seen.add(line)
            rows.append((line, rebuildable))
    return rows


def write_manifest(log_dir, rows, control):
    os.makedirs(log_dir, mode=0o750, exist_ok=True)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    manifest = os.path.join(log_dir, f"{stamp}-paths.jsonl")
    fd = os.open(manifest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
    with os.fdopen(fd, "w") as fh:
        fh.write(json.dumps({"control": control}) + "\n")
        for path, rebuildable in rows:
            fh.write(json.dumps({"planned": path, "rebuildable": rebuildable}) + "\n")
    return manifest


def interrupted(signum, frame):
    raise KeyboardInterrupt(f"signal {signum}")


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--paths", required=True, help="file of approved exact paths, one per line")
    p.add_argument("--control", required=True,
                   help="a path a live process is known to use; the run aborts unless it is reported live")
    p.add_argument("--execute", action="store_true", help="delete; without it this is a dry run")
    p.add_argument("--min-idle-days", type=float, default=7,
                   help="keep a path with any change inside this many days (rebuildable lines skip it)")
    p.add_argument("--log-dir", default=DEFAULT_LOG_DIR, help="folder for the manifests")
    p.add_argument("--df-path", default="/", help="filesystem whose used space is reported per delete")
    p.add_argument("--no-root-check", action="store_true", help=argparse.SUPPRESS)  # tests only
    return p.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    usage = None
    if os.geteuid() != 0 and not args.no_root_check:
        usage = "run as root, or it cannot see every process"
    elif args.min_idle_days < 0:
        usage = "--min-idle-days must not be negative"
    elif sys.version_info < (3, 11):
        usage = "needs Python 3.11 or newer, for a symlink-safe delete"
    elif not os.path.isdir("/proc/self"):
        usage = "needs /proc (Linux)"
    rows = []
    if not usage:
        try:
            rows = read_paths(args.paths)
        except (OSError, ValueError) as exc:
            usage = f"cannot use --paths: {exc}"
    if not usage and not rows:
        usage = "--paths lists no path"
    if usage:
        say(f"USAGE: {usage}")
        return 2
    try:
        control = live_pids(os.path.realpath(args.control)) if os.path.exists(args.control) else []
    except Abort as exc:
        say(f"ABORT: {exc}. Nothing deleted.")
        return 1
    if not control:
        say(f"ABORT: the positive control {args.control} reports no live process, so the process "
            "check cannot be trusted. Nothing deleted.")
        return 1
    say(f"control: {args.control} is named by {len(control)} live process(es), e.g. pid {control[0]}")
    manifest = None
    if args.execute:
        try:
            manifest = write_manifest(args.log_dir, rows, args.control)
            man = open(manifest, "a", buffering=1)
        except OSError as exc:
            say(f"ABORT: cannot write the manifest: {exc}. Nothing deleted.")
            return 1
        say(f"manifest: {manifest}")
    counts = {"deleted": 0, "would delete": 0, "gone": 0, "kept": 0, "failed": 0}
    planned_bytes = 0
    try:
        start_used = used_bytes(args.df_path)
    except OSError as exc:
        say(f"USAGE: cannot read --df-path {args.df_path}: {exc}")
        return 2
    code = 0
    for path, rebuildable in rows:
        line = {"path": path}
        try:
            mounts = mount_points()
            why, size, pids = check(path, rebuildable, args.min_idle_days, time.time(), mounts)
            line["bytes"] = size
            if why:
                key = "gone" if why == "gone" else "kept"
                counts[key] += 1
                line["result"] = why
                if pids:
                    line["pids"] = pids[:10]
            elif not args.execute:
                counts["would delete"] += 1
                planned_bytes += size
                line["result"] = "would delete"
            else:
                before = used_bytes(args.df_path)
                remove(path)
                if os.path.lexists(path):
                    raise OSError("still there after the delete")
                counts["deleted"] += 1
                try:
                    freed = round((before - used_bytes(args.df_path)) / 1073741824, 2)
                except OSError:
                    freed = None
                line.update(result="deleted", df_freed_gb=freed)
        except OSError as exc:
            counts["failed"] += 1
            code = 3
            line.update(result="FAILED", error=str(exc))
        except (Abort, KeyboardInterrupt) as exc:
            counts["failed"] += 1
            line.update(result="INTERRUPTED", error=repr(exc))
            say(json.dumps(line))
            if manifest:
                try:
                    man.write(json.dumps(line) + "\n")
                except (OSError, ValueError):
                    say("WARNING: the manifest lacks this line; trust this output")
            say("INTERRUPTED: this path may be partly deleted; later paths were not touched.")
            code = 3
            break
        say(json.dumps(line))
        if manifest:
            try:
                man.write(json.dumps(line) + "\n")
            except (OSError, ValueError) as exc:
                say(f"STOPPED: cannot add results to the manifest: {exc}. Later paths were not touched.")
                code = 3
                break
    try:
        freed_total = round((start_used - used_bytes(args.df_path)) / 1073741824, 2)
    except OSError:
        freed_total = None
    summary = {"summary": counts, "df_freed_gb": freed_total}
    if not args.execute:
        summary["would_free_gb"] = round(planned_bytes / 1073741824, 2)
        say(json.dumps(summary))
        say("dry run: nothing deleted")
        return code
    try:
        man.write(json.dumps(summary) + "\n")
        man.close()
    except (OSError, ValueError):
        say("WARNING: the manifest may lack the summary; trust this output")
        code = 3
    say(json.dumps(summary))
    return code


if __name__ == "__main__":
    code = main()
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except OSError:
        pass
    os._exit(code)
