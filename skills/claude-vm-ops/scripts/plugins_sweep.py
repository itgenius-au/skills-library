#!/usr/bin/env python3
"""Sweep old Claude Code plugin versions and plugins/.trash on the shared VM, run by hand.

Default is a dry run. It deletes only with --execute. Run it as root:
    sudo -n python3 -I /path/to/plugins_sweep.py --list > plan.jsonl
    sudo -n python3 -I /path/to/plugins_sweep.py --execute --max-items N --max-gb G

For each account under /home that has a running claude process, in
~/.claude/plugins/cache/<marketplace>/<plugin>/<version>/ it keeps:
    the newest 5 versions (by the version folder's mtime);
    every version newer than the account's oldest running claude process;
    the newest version older than that process (the one it may have started with);
    any version a live process names (cwd, root, program, open or mapped files,
    command line, environment);
    any version named as an installPath in ~/.claude/plugins/installed_plugins.json;
and plans the rest. In ~/.claude/plugins/.trash/ it plans an entry only when it was moved
there (mtime and ctime) before that oldest process started and no live process names it.
An account with no claude-named process (any process whose command line holds "claude") is
skipped whole: its oldest session is unknown. The loose match can only move the cutoff earlier.

Each path is checked again just before its delete: it still exists, is not a symlink, is
its own canonical path, holds no mount point, the keep rule on its plugin's versions as they
are now still plans it, it is still older than the account's oldest running claude process,
is not in installed_plugins.json, and no live process names it (the process list is read
again when it is older than --refresh-seconds).

An --execute run writes a manifest under /var/log/claude-vm-tmp-sweep/ before the first
delete: one line per planned item, then one line per result, then a summary.

Exit codes:
    0  dry run finished, or every planned item was handled
    1  ABORT: a check failed or the plan is over a limit. Nothing was deleted
    2  usage error. Nothing was deleted
    3  ran, but some deletes failed or the run was interrupted. Deletion may be partial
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

KEEP_NEWEST = 5
DEFAULT_LOG_DIR = "/var/log/claude-vm-tmp-sweep"
MANIFEST_KEEP_DAYS = 90
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
USE_CTIME = True  # main() turns this off for a fixture home root: a test cannot backdate ctime
GONE = (errno.ENOENT, errno.ESRCH)  # the process or file went away: not a failed read


class Abort(Exception):
    """A check failed, so no path can be judged safely."""


def say(message, stream=None):
    """Print a report line. A dead terminal must not stop a run or change its exit code."""
    try:
        print(message, file=stream or sys.stdout, flush=True)
    except (OSError, ValueError):
        pass


# --- processes ---------------------------------------------------------------


def strict():
    """As root every /proc read must work: a failed read (other than a process that ended) aborts.
    A non-root run (fixture tests only) cannot read other users' processes, so it is lenient."""
    return os.geteuid() == 0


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


def _failed(path, exc):
    # A process reaped during the read can give EACCES: only a process still there counts.
    if exc.errno not in GONE and strict() and not _process_gone(path):
        raise Abort(f"cannot read {path}: {exc}") from exc


def _read(path, mode="rb"):
    try:
        with open(path, mode) as fh:
            return fh.read()
    except OSError as exc:
        _failed(path, exc)
        return None


def _readlink(path):
    try:
        return os.readlink(path)
    except OSError as exc:
        _failed(path, exc)
        return None


def boot_time():
    for line in (_read("/proc/stat", "r") or "").splitlines():
        if line.startswith("btime "):
            return float(line.split()[1])
    raise Abort("cannot read the boot time from /proc/stat")


def claude_starts():
    """Return {uid: start time (epoch) of that uid's oldest process whose command line names claude}.

    A loose match ("claude" anywhere in the command line) can only make the oldest start
    earlier, which keeps more versions, never fewer.
    """
    boot = boot_time()
    hz = os.sysconf("SC_CLK_TCK")
    oldest = {}
    saw_self = False
    me = str(os.getpid())
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        cmd = _read(f"/proc/{pid}/cmdline")
        raw = _read(f"/proc/{pid}/stat", "r")
        try:
            uid = os.stat(f"/proc/{pid}").st_uid
        except OSError as exc:
            _failed(f"/proc/{pid}/", exc)
            continue
        if pid == me:
            saw_self = cmd is not None and raw is not None
        if not cmd or b"claude" not in cmd or not raw or pid == me:
            continue
        try:
            start = boot + int(raw.rsplit(")", 1)[1].split()[19]) / hz
        except (IndexError, ValueError) as exc:
            if strict():
                raise Abort(f"cannot parse /proc/{pid}/stat") from exc
            continue
        oldest[uid] = min(start, oldest.get(uid, start))
    if not saw_self:
        raise Abort("this process could not read its own /proc entry")
    return oldest


def live_references():
    """Return every path-like string a live process names, as one text for substring checks."""
    parts = []
    me = str(os.getpid())
    saw_self = False
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        base = f"/proc/{pid}"
        if pid == me:
            saw_self = os.path.exists(f"{base}/cmdline")
            continue
        for link in ("cwd", "root", "exe"):
            parts.append(_readlink(f"{base}/{link}") or "")
        try:
            fds = os.listdir(f"{base}/fd")
        except OSError as exc:
            _failed(f"{base}/fd", exc)
            fds = []
        for fd in fds:
            parts.append(_readlink(f"{base}/fd/{fd}") or "")
        for name in ("maps", "cmdline", "environ"):
            data = _read(f"{base}/{name}")
            if data:
                parts.append(data.decode("utf-8", "surrogateescape").replace("\0", "\n"))
    if not saw_self:
        raise Abort("this process could not read its own /proc entry")
    return "\n".join(p for p in parts if "/" in p)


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


def has_mount(path, mounts):
    """True when a mount point is at path or anywhere under it."""
    return any(m == path or m.startswith(path + "/") for m in mounts)


def is_named(path, references):
    """True when a live process names path itself or anything under it."""
    return path in references  # substring: names inside a longer path or a list count too


# --- planning ----------------------------------------------------------------


def size_of(path):
    """Bytes on disk under path, on its own filesystem. None when it cannot be read in full."""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    total, device = st.st_blocks * 512, st.st_dev
    try:
        if os.lstat(os.path.dirname(path)).st_dev != device:
            return None  # the path itself is a mount point
    except OSError:
        return None
    if not stat.S_ISDIR(st.st_mode):
        return total
    errors = []
    for dirpath, dirnames, filenames in os.walk(path, onerror=errors.append):
        for name in dirnames + filenames:
            try:
                entry = os.lstat(os.path.join(dirpath, name))
            except OSError:
                return None
            if entry.st_dev != device:
                return None
            total += entry.st_blocks * 512
    return None if errors else total


def installed_paths(plugins_dir):
    """Return the set of installPath values in installed_plugins.json. Raise ValueError if unreadable."""
    path = os.path.join(plugins_dir, "installed_plugins.json")
    if not os.path.lexists(path):
        return set()
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh)
    found = set()

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "installPath" and isinstance(value, str):
                    found.add(os.path.normpath(value))
                else:
                    walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(data)
    return found


def entry_time(st, kind):
    """The time a cache version is judged by (mtime), or a trash entry's move time (mtime, ctime)."""
    if kind == "trash" and USE_CTIME:
        return max(st.st_mtime, st.st_ctime)
    return st.st_mtime


def real_dirs(folder):
    """Yield (name, path) of each real (not symlinked) folder in folder, sorted."""
    try:
        names = sorted(os.listdir(folder))
    except OSError as exc:
        if exc.errno in GONE:
            return
        raise  # a folder that cannot be listed must not read as an empty one
    for name in names:
        path = os.path.join(folder, name)
        try:
            st = os.lstat(path)
        except OSError as exc:
            if exc.errno in GONE:
                continue
            raise  # an entry that cannot be read must not drop out of the keep set
        if stat.S_ISDIR(st.st_mode):
            yield name, path


def keep_set(versions, oldest):
    """versions: [(mtime, path)]. Return the paths the age rule keeps."""
    versions = sorted(versions)
    keep = {p for _, p in versions[-KEEP_NEWEST:]}
    older = [p for t, p in versions if t < oldest]
    if older:
        keep.add(older[-1])
    keep |= {p for t, p in versions if t >= oldest}
    return keep


def plugin_versions(plugin):
    versions = []
    for _, vpath in real_dirs(plugin):
        try:
            versions.append((os.lstat(vpath).st_mtime, vpath))
        except OSError as exc:
            if exc.errno not in GONE:
                raise
    return versions


def versions_to_sweep(versions, oldest, installed, references):
    """versions: [(mtime, path)]. Return (planned paths, kept count) under the keep rule."""
    versions = sorted(versions)
    keep = keep_set(versions, oldest)
    planned = [p for _, p in versions
               if p not in keep and os.path.normpath(p) not in installed and not is_named(p, references)]
    return planned, len(versions) - len(planned)


def plan_account(home, uid, oldest, references, report):
    """Return (plan items, kept count, notes) for one account's home folder."""
    plugins_dir = os.path.join(home, ".claude", "plugins")
    items, kept, notes = [], 0, []
    if not os.path.isdir(plugins_dir) or os.path.islink(plugins_dir):
        return items, kept, notes
    if oldest is None:
        notes.append(f"{home}: no running claude process, skipped")
        return items, kept, notes
    try:
        installed = installed_paths(plugins_dir)
    except (OSError, ValueError) as exc:
        notes.append(f"{home}: cannot read installed_plugins.json ({exc}), skipped")
        return items, kept, notes
    cache = os.path.join(plugins_dir, "cache")
    if os.path.isdir(cache) and not os.path.islink(cache):
        for _, market in real_dirs(cache):
            for _, plugin in real_dirs(market):
                versions = plugin_versions(plugin)
                planned, k = versions_to_sweep(versions, oldest, installed, references)
                kept += k
                for path in planned:
                    size = size_of(path)
                    if size is None:
                        kept += 1
                        continue
                    items.append({"kind": "cache", "home": home, "uid": uid, "path": path,
                                  "bytes": size, "oldest_proc": oldest})
    trash = os.path.join(plugins_dir, ".trash")
    if os.path.isdir(trash) and not os.path.islink(trash):
        for name in sorted(os.listdir(trash)):
            path = os.path.join(trash, name)
            try:
                st = os.lstat(path)
            except OSError:
                kept += 1
                continue
            if stat.S_ISLNK(st.st_mode) or entry_time(st, "trash") >= oldest or is_named(path, references):
                kept += 1
                continue
            size = size_of(path)
            if size is None:
                kept += 1
                continue
            items.append({"kind": "trash", "home": home, "uid": uid, "path": path,
                          "bytes": size, "oldest_proc": oldest})
    return items, kept, notes


def accounts(home_root):
    """Yield (home folder, uid) for each real folder under home_root. The uid is the folder's owner."""
    for _, home in real_dirs(home_root):
        try:
            yield home, os.lstat(home).st_uid
        except OSError:
            continue


def build_plan(home_root, starts, references, report):
    plan, kept, notes = [], 0, []
    for home, uid in accounts(home_root):
        items, k, n = plan_account(home, uid, starts.get(uid), references, report)
        plan.extend(items)
        kept += k
        notes.extend(n)
    return plan, kept, notes


# --- deleting ----------------------------------------------------------------


def remove(root, path):
    """Delete path, which must be under root, refusing any symlink on the way down from /."""
    if not path.startswith(root.rstrip("/") + "/") or os.path.normpath(path) != path:
        raise OSError(f"{path} is not under {root}")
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


def recheck(item, starts, references, mounts=()):
    """Return None when item may still be deleted, else the reason to keep it."""
    path = item["path"]
    try:
        st = os.lstat(path)
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            return "gone"
        raise
    if stat.S_ISLNK(st.st_mode) or os.path.realpath(path) != path:
        return "kept: symlink or not canonical"
    if has_mount(path, mounts):
        return "kept: a mount point is at or under it"
    oldest = starts.get(item["uid"])
    if oldest is None:
        return "kept: no running claude process"
    if entry_time(st, item["kind"]) >= oldest:
        return "kept: newer than the oldest running claude process"
    if item["kind"] == "cache":
        # Apply the keep rule again on the plugin's versions as they are now.
        if path in keep_set(plugin_versions(os.path.dirname(path)), oldest):
            return "kept: the keep rule keeps it now"
        try:
            installed = installed_paths(os.path.join(item["home"], ".claude", "plugins"))
        except (OSError, ValueError):
            return "kept: cannot read installed_plugins.json"
        if os.path.normpath(path) in installed:
            return "kept: in installed_plugins.json"
    if is_named(path, references):
        return "kept: a live process names it"
    if size_of(path) is None:
        return "kept: cannot read it in full, or it crosses filesystems"
    return None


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


def run_deletes(plan, refresh_seconds, record=None):
    """Delete the plan. Return (deleted, kept, failed, bytes freed)."""
    record = record or Recorder()
    done = skipped = failed = freed = 0
    starts = references = None
    read_at = 0.0
    for item in plan:
        path = item["path"]
        if not record.ok:
            failed += 1
            say(f"STOPPED before {path}: the manifest cannot record results. Later items were not touched.")
            break
        try:
            if references is None or time.monotonic() - read_at > refresh_seconds:
                starts, references = claude_starts(), live_references()
                read_at = time.monotonic()
            why = recheck(item, starts, references, mount_points())
            if why == "gone":
                done += 1
                record({"path": path, "result": "gone"})
                continue
            if why:
                skipped += 1
                record({"path": path, "result": why})
                continue
            remove(os.path.join(item["home"], ".claude", "plugins"), path)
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
    manifest = os.path.join(log_dir, f"{stamp}-plugins.jsonl")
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


# --- main --------------------------------------------------------------------


def interrupted(signum, frame):
    raise KeyboardInterrupt(f"signal {signum}")


def parse_args(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--execute", action="store_true", help="delete; without it this is a dry run")
    p.add_argument("--list", action="store_true",
                   help="dry run: print every planned item to stdout as JSON lines, and the report to stderr")
    p.add_argument("--home-root", default="/home", help="folder of account homes; anything but /home is for tests")
    p.add_argument("--log-dir", default=DEFAULT_LOG_DIR, help="folder for the manifests")
    p.add_argument("--max-gb", type=float, default=40, help="--execute aborts above this planned size")
    p.add_argument("--max-items", type=int, default=15000, help="--execute aborts above this planned count")
    p.add_argument("--refresh-seconds", type=float, default=30,
                   help="read the processes again before a delete when the last read is older than this")
    return p.parse_args(argv)


def main(argv=None):
    global USE_CTIME
    args = parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="backslashreplace")
        except AttributeError:
            pass
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    home_root = os.path.abspath(args.home_root)
    USE_CTIME = home_root == "/home"
    usage = None
    if home_root == "/" or not os.path.isdir(home_root) or os.path.islink(home_root):
        usage = f"--home-root must be a real folder and not /: {home_root}"
    elif home_root == "/home" and os.geteuid() != 0:
        usage = "run as root, or it cannot see every process or account"
    elif args.execute and args.list:
        usage = "--list is for a dry run; do not pass it with --execute"
    elif args.max_items < 0 or args.max_gb < 0 or args.refresh_seconds < 0:
        usage = "--max-items, --max-gb and --refresh-seconds must not be negative"
    elif sys.version_info < (3, 11):
        usage = "needs Python 3.11 or newer, for a symlink-safe delete"
    elif not os.path.isdir("/proc/self"):
        usage = "needs /proc (Linux)"
    if usage:
        say(f"USAGE: {usage}")
        return 2
    report = sys.stderr if args.list else sys.stdout
    try:
        plan, kept, notes = build_plan(home_root, claude_starts(), live_references(), report)
    except (Abort, OSError, KeyboardInterrupt) as exc:
        say(f"ABORT: {exc!r}. Nothing deleted.", report)
        return 1
    for note in notes:
        say(note, report)
    for home in sorted({i["home"] for i in plan}):
        for kind in ("cache", "trash"):
            rows = [i for i in plan if i["home"] == home and i["kind"] == kind]
            if rows:
                size = sum(i["bytes"] for i in rows)
                say(f"{home} {kind}: plan {len(rows)} folders, {size / 1073741824:.1f} GB", report)
    total = sum(i["bytes"] for i in plan)
    over = len(plan) > args.max_items or total > args.max_gb * 1073741824
    say(f"kept: {kept}", report)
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
    done, skipped, failed, freed = run_deletes(plan, args.refresh_seconds, record)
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
