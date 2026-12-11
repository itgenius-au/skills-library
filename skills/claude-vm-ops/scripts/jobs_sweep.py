#!/usr/bin/env python3
"""Sweep the tmp/ scratch of finished Claude Code background jobs on the shared VM, run by hand.

Default is a dry run. It deletes only with --execute. Run it as root:
    sudo -n python3 -I /path/to/jobs_sweep.py --list > plan.jsonl
    sudo -n python3 -I /path/to/jobs_sweep.py --execute --max-jobs N --max-gb G
    sudo -n python3 -I /path/to/jobs_sweep.py --execute --max-jobs N --max-gb G --only jobs.txt

It looks at <home>/.claude/jobs/<id>/tmp for every account. It deletes only what is INSIDE tmp/:
tmp/ itself stays, with the same owner and mode, so the job folder keeps its shape. It never
touches state.json, the timeline or anything else in the job folder.

A job is kept (the first reason found is reported) unless ALL of these hold:
    state.json reads "done";
    the job id is not in that account's <home>/.claude/jobs/pins.json (a JSON list of job ids);
    no file or folder under tmp/ has a modification time in the last 7 days (.git folders are
    skipped when reading ages);
    no live process names the job folder or its session id (cwd, root, exe, open files, mapped
    files, command line, environment);
    nothing under tmp/ is a mount point, is on another filesystem, or cannot be read;
    every clone under tmp/ (a work tree, a bare repository, a repository kept in .git/modules)
    has a remote, is clean (untracked files count), has no stash, has no linked worktree outside
    tmp/, is not a linked worktree of a repo outside tmp/, hides no change behind an assume-unchanged or
    skip-worktree flag (a sparse checkout is kept for that reason), runs no program from its own
    config on files, and has no ref and no
    checked-out commit that is on no remote, unless that commit is listed in --verified-heads.

"On a remote" means a remote-tracking ref in the clone (refs/remotes/*). Nothing here asks the
remote: a branch that was deleted or force-pushed upstream after the clone's last fetch still
reads as pushed. jobs_unpushed.py is the check against GitHub.

Every rule is checked at plan time AND again right before each delete. Git runs as the clone's
owner (never as root), with a clean environment and `--no-optional-locks -c safe.directory=*`, so
a check writes nothing and no program from a clone's config runs with root's rights.

Deletion opens tmp/ component by component without following symlinks, checks that it is the same
folder the check saw, and removes entries relative to that handle.

An --execute run writes a manifest before the first delete: one plan line per job, then one result
line per job (deleted, kept: <reason>, or FAILED: <error>), then a summary line.

Exit codes:
    0  dry run finished, or every planned job was handled
    1  ABORT: a check failed, the manifest cannot be written, or the plan is over a limit.
       Nothing was deleted
    2  usage error. Nothing was deleted
    3  ran, but some deletes failed or the run was interrupted. Deletion may be partial
"""
import argparse
import datetime
import functools
import glob
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import time

GITNAME = ".git"
DEFAULT_JOBS_GLOB = "/home/*/.claude/jobs"
DEFAULT_LOG_DIR = "/var/log/claude-vm-jobs-sweep"
IDLE_DAYS = 7
GIT_TIMEOUT = 120
GIT_BIN = shutil.which("git") or "git"
GIT_FLAGS = [
    "--no-optional-locks",
    "-c", "safe.directory=*",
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
GIT_ENV = {
    "PATH": "/usr/local/bin:/usr/bin:/bin",
    "HOME": "/nonexistent",
    "LC_ALL": "C",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": "/dev/null",
    "GIT_ATTR_NOSYSTEM": "1",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_NO_LAZY_FETCH": "1",
    "GIT_OPTIONAL_LOCKS": "0",
}
# A clone's own config can name a program that git runs on files (a filter) or pull in more config.
RISKY_CONFIG = re.compile(r"^(filter\..*\.(clean|smudge|process)|include\..*|includeif\..*)$", re.I)
SHA = re.compile(r"^[0-9a-f]{40}([0-9a-f]{24})?$")


class Abort(Exception):
    """A check failed, so no job can be judged safely."""


def say(message, stream=None):
    """Print a report line. A dead terminal must not stop a run or change its exit code."""
    try:
        print(message, file=stream or sys.stdout, flush=True)
    except (OSError, ValueError):
        pass


# ---------------------------------------------------------------- live processes

# Cleared on each read of the processes, so a symlink changed between reads is seen.
real_path = functools.lru_cache(maxsize=None)(os.path.realpath)


def read_tokens(path):
    """Return the NUL-separated tokens of a /proc file, [] when the process is gone, or None when denied."""
    try:
        with open(path, "rb") as fh:
            return fh.read().decode("utf-8", "surrogateescape").split("\0")
    except PermissionError:
        return None
    except OSError:
        return []


def process_text(pid):
    """Return (one text of everything process pid names, whether its cwd was readable, whether any read was denied)."""
    base = f"/proc/{pid}"
    parts, denied, cwd_ok = [], False, False
    for name in ("cwd", "root", "exe"):
        try:
            parts.append(os.readlink(f"{base}/{name}"))
            cwd_ok = cwd_ok or name == "cwd"
        except PermissionError:
            denied = True
        except OSError:
            pass  # gone, or a kernel thread
    try:
        for fd in os.listdir(f"{base}/fd"):
            try:
                parts.append(os.readlink(f"{base}/fd/{fd}"))
            except PermissionError:
                denied = True  # this link could be the only reference to a job
            except OSError:
                pass
    except PermissionError:
        denied = True
    except OSError:
        pass
    try:
        with open(f"{base}/maps", encoding="utf-8", errors="surrogateescape") as fh:
            for line in fh:
                fields = line.rstrip("\n").split(None, 5)
                if len(fields) == 6:
                    parts.append(fields[5])
    except PermissionError:
        denied = True
    except OSError:
        pass
    for name in ("cmdline", "environ"):
        tokens = read_tokens(f"{base}/{name}")
        if tokens is None:
            denied = True
            continue
        parts.extend(tokens)
        for token in tokens:  # a path can reach the job through a symlink: keep where it really points
            value = token.partition("=")[2] if "=" in token and not token.startswith("/") else token
            if value.startswith("/"):
                parts.append(real_path(value))
    return "\n".join(parts), cwd_ok, denied


def live_references():
    """Return one text per live process.

    Abort when this process cannot read its own entry, or when root is denied a read: a process
    that cannot be read cannot be ruled out.
    """
    real_path.cache_clear()
    texts, denied_pids = [], []
    saw_self = False
    me = str(os.getpid())
    try:
        names = os.listdir("/proc")
    except OSError as exc:
        raise Abort(f"cannot read /proc: {exc}") from exc
    for name in names:
        if not name.isdigit():
            continue
        text, cwd_ok, denied = process_text(name)
        if name == me:
            saw_self = cwd_ok
        if denied:
            denied_pids.append(name)
        texts.append(text)
    if not saw_self:
        raise Abort("this process could not read its own /proc entry")
    if denied_pids and os.geteuid() == 0:
        raise Abort(f"root was denied a read of /proc/{denied_pids[0]} ({len(denied_pids)} processes)")
    return texts


def referenced(texts, job, sid):
    names = {job, real_path(job)}
    return any(any(n in text for n in names) or (sid and sid in text) for text in texts)


# ---------------------------------------------------------------- git

def run_as(owner):
    """Return the subprocess arguments that drop root to the owner of the clone."""
    if os.geteuid() != 0:
        return {}
    if owner is None or owner[0] == 0:
        raise OSError("owned by root: its config cannot be run safely as root")
    return {"user": owner[0], "group": owner[1], "extra_groups": []}


def git(args, cwd, owner, extra=()):
    result = subprocess.run([GIT_BIN, *GIT_FLAGS, *extra, *args], cwd=cwd, capture_output=True, text=True,
                            timeout=GIT_TIMEOUT, errors="replace", env=GIT_ENV, **run_as(owner))
    if result.returncode != 0:
        raise RuntimeError(f"git {args[0]} rc={result.returncode}: {result.stderr.strip()[:160]}")
    return result.stdout.strip()


def commit_tips(repo, owner):
    """Return [(ref name, commit)] for every ref outside refs/remotes (and the stash), and HEAD.

    A ref that does not lead to a commit (a tag on a tree or a blob) holds no commit, so it is skipped.
    """
    out = git(["for-each-ref", "--format=%(objecttype) %(objectname) %(*objecttype) %(*objectname) %(refname)"],
              repo, owner)
    tips, seen = [], set()

    def add(name, commit):
        if commit and commit not in seen:
            seen.add(commit)
            tips.append((name, commit))

    for line in out.splitlines():
        kind, oid, deref_kind, deref_oid, ref = (line.split(" ") + [""] * 5)[:5]
        if not ref or ref.startswith("refs/remotes/") or ref == "refs/stash":
            continue
        if kind == "commit":
            add(ref, oid)
        elif kind == "tag" and deref_kind == "commit":
            add(ref, deref_oid)
        elif kind == "tag" and deref_kind == "tag":  # a tag of a tag: let git peel it
            try:
                add(ref, git(["rev-parse", "--verify", "-q", ref + "^{commit}"], repo, owner))
            except RuntimeError:
                pass  # it ends at a tree or a blob
    try:
        add("HEAD", git(["rev-parse", "--verify", "-q", "HEAD"], repo, owner))
    except RuntimeError:
        pass  # no commit yet
    return tips


def unpushed_tips(repo, owner):
    """Return [(ref name, commit)] for every tip that no remote-tracking ref contains."""
    tips = commit_tips(repo, owner)
    if not tips:
        return []
    if git(["rev-list", "--count", *[commit for _, commit in tips], "--not", "--remotes"], repo, owner) == "0":
        return []  # one call settles the common case: every tip is on a remote
    return [t for t in tips if git(["rev-list", "--count", t[1], "--not", "--remotes"], repo, owner) != "0"]


def gitdir_problem(repo, kind, tmp):
    """Return (the folder git must find for this clone, or None; why the clone must be kept, or None)."""
    inside = os.path.realpath(tmp) + os.sep
    if kind == "bare":
        return repo, None
    dotgit = os.path.join(repo, GITNAME)
    if os.path.islink(dotgit):
        return None, ".git is a symlink"
    if os.path.isdir(dotgit):
        return dotgit, None
    if not os.path.isfile(dotgit):
        return None, "no .git"
    try:
        with open(dotgit, encoding="utf-8", errors="replace") as fh:
            line = fh.read().strip()
    except OSError as exc:
        return None, f"unreadable gitfile: {exc}"
    if not line.startswith("gitdir:"):
        return None, "unreadable gitfile: no gitdir line"
    gitdir = os.path.realpath(os.path.join(repo, line.split(":", 1)[1].strip()))
    if not (gitdir + os.sep).startswith(inside):
        return None, "linked worktree of a repo outside tmp"
    try:
        with open(os.path.join(gitdir, "commondir"), encoding="utf-8") as fh:
            common = os.path.realpath(os.path.join(gitdir, fh.read().strip()))
        if not (common + os.sep).startswith(inside):
            return None, "linked worktree of a repo outside tmp"
    except FileNotFoundError:
        pass
    except OSError as exc:
        return None, f"unreadable gitfile: {exc}"
    return gitdir, None


def linked_worktree_problem(gitdir, tmp):
    """A linked worktree of this clone that lives outside tmp/ (and still exists) would lose its repository."""
    worktrees = os.path.join(gitdir, "worktrees")
    if not os.path.isdir(worktrees):
        return None
    inside = os.path.realpath(tmp) + os.sep
    for name in os.listdir(worktrees):
        try:
            with open(os.path.join(worktrees, name, "gitdir"), encoding="utf-8") as fh:
                target = os.path.realpath(os.path.dirname(fh.read().strip()))
        except OSError:
            return "has a linked worktree it cannot read"
        if not (target + os.sep).startswith(inside) and os.path.exists(target):
            return "has a linked worktree outside tmp"
    return None


def repo_config_problem(repo, kind, tmp, owner):
    """First pass: is it safe to run state commands (status, log) in this clone? Returns why not, or None.

    Nothing here runs a program from the clone: it only reads folders and config.
    """
    try:
        expect, why = gitdir_problem(repo, kind, tmp)
        if why:
            return why
        if os.lstat(repo).st_uid != owner[0]:
            return "owned by another account than the job"
        why = linked_worktree_problem(expect, tmp)
        if why:
            return why
        top = os.path.realpath(git(["rev-parse", "--absolute-git-dir"], repo, owner))
        if top != os.path.realpath(expect) or not (top + os.sep).startswith(os.path.realpath(tmp) + os.sep):
            return "check failed: git found another repository than this folder's own"
        config = git(["config", "--list", "--name-only", "-z"], repo, owner).replace("\0", "\n")
        if any(RISKY_CONFIG.match(key) for key in config.splitlines()):
            return "its config runs a program on files"
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        return f"check failed: {exc}"
    return None


def repo_state_problem(repo, kind, verified, owner):
    """Second pass: return why this clone must be kept (its state), or None."""
    work = ["--work-tree", os.path.realpath(repo)]  # a flag, not `-c core.worktree`, which a submodule would inherit
    try:
        if not git(["remote"], repo, owner):
            return "no remote"
        if kind == "work":
            if git(["status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none"], repo, owner,
                   extra=work):
                return "dirty"
            flags = git(["ls-files", "-v"], repo, owner, extra=work)
            if any(line[:1].islower() or line[:1] == "S" for line in flags.splitlines()):
                return "a flag hides changes (assume-unchanged or skip-worktree)"
        if git(["for-each-ref", "refs/stash"], repo, owner):
            return "stash"
        if [t for t in unpushed_tips(repo, owner) if t[1] not in verified]:
            return "unpushed heads"
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        return f"check failed: {exc}"
    return None


def repo_problems(repos, tmp, verified, owner):
    """Return [{"repo", "problem"}] for the clones that keep the job.

    Every clone's config is read before any state command runs: a parent's `git status` also
    runs inside its submodules, so one clone with a risky config must stop all of them.
    """
    found = []
    for repo, kind in repos:
        why = repo_config_problem(repo, kind, tmp, owner)
        if why:
            found.append({"repo": repo, "problem": why})
    if found:
        return found
    for repo, kind in repos:
        why = repo_state_problem(repo, kind, verified, owner)
        if why:
            found.append({"repo": repo, "problem": why})
    return found


# ---------------------------------------------------------------- one job

def mount_points(path="/proc/self/mountinfo"):
    """Return every mount point on the machine. Raise OSError when they cannot be read."""
    points = set()
    with open(path, encoding="utf-8", errors="surrogateescape") as fh:
        for line in fh:
            fields = line.split(" ")
            if len(fields) > 4:
                points.add(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), fields[4]))
    return points


def looks_bare(root, dirs, files):
    return "HEAD" in files and "objects" in dirs and "refs" in dirs


def scan_tmp(tmp):
    """Return (newest mtime outside .git folders, [(clone root, kind)], problems that keep the job)."""
    newest = os.lstat(tmp).st_mtime
    device = os.lstat(tmp).st_dev
    repos, problems = [], []
    for root, dirs, files in os.walk(tmp, onerror=lambda exc: problems.append(f"unreadable: {exc}")):
        if GITNAME in dirs or GITNAME in files:
            repos.append((root, "work"))
        elif looks_bare(root, dirs, files):
            repos.append((root, "bare"))
        for name in list(dirs):
            if os.lstat(os.path.join(root, name)).st_dev != device:
                problems.append(f"another filesystem: {os.path.join(root, name)}")
                dirs.remove(name)
        if GITNAME in dirs:
            modules = os.path.join(root, GITNAME, "modules")
            for sub_root, sub_dirs, sub_files in os.walk(modules):
                if looks_bare(sub_root, sub_dirs, sub_files):
                    repos.append((sub_root, "bare"))
            dirs.remove(GITNAME)
        for name in dirs + files:
            try:
                newest = max(newest, os.lstat(os.path.join(root, name)).st_mtime)
            except OSError as exc:
                problems.append(f"unreadable: {exc}")
    return newest, repos, problems


def size_bytes(path):
    out = subprocess.run(["du", "-xsk", path], capture_output=True, text=True, timeout=600)
    if out.returncode != 0 or not out.stdout.strip():
        raise OSError(f"du failed: {out.stderr.strip()[:120]}")
    return int(out.stdout.split()[0]) * 1024


def pinned_ids(jobs_dir):
    """Return the set of pinned job ids, or raise ValueError when pins.json cannot be trusted."""
    path = os.path.join(jobs_dir, "pins.json")
    if os.path.islink(path) and not os.path.exists(path):
        raise ValueError("pins.json is a broken link")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return set()
    except (OSError, ValueError) as exc:
        raise ValueError(f"pins.json unreadable: {exc}") from exc
    if not isinstance(data, list) or not all(isinstance(item, str) for item in data):
        raise ValueError("pins.json is not a list of job ids")
    return set(data)


def cheap_checks(job, row, texts, idle_days, now):
    """The checks that can change at any moment: state, pins, folder, mounts, ages, live processes.

    Fills row. Returns (why the job must be kept, or None; the clones under tmp/; the owner of tmp/).
    judge() runs them, then the slow git and size checks, then these again.
    """
    jobs_dir, job_id = os.path.split(job)
    tmp = os.path.join(job, "tmp")
    if os.path.islink(jobs_dir) or os.path.islink(job):
        return "the job folder is a symlink", [], None
    try:
        with open(os.path.join(job, "state.json"), encoding="utf-8") as fh:
            state = json.load(fh)
    except (OSError, ValueError) as exc:
        return f"state.json unreadable: {exc}", [], None
    if not isinstance(state, dict):
        return "state.json is not an object", [], None
    row["state"] = state.get("state")
    row["name"] = str(state.get("name", ""))[:70]
    sid = str(state.get("sessionId") or "")
    row["sid"] = sid
    if row["state"] != "done":
        return f"state {row['state']}", [], None
    try:
        if job_id in pinned_ids(jobs_dir):
            return "pinned", [], None
    except ValueError as exc:
        return str(exc), [], None
    try:
        tmp_stat = os.lstat(tmp)
    except OSError:
        return "no tmp folder", [], None
    if not stat.S_ISDIR(tmp_stat.st_mode):
        return "no tmp folder", [], None
    row["real_tmp"] = os.path.realpath(tmp)
    row["tmp_id"] = [tmp_stat.st_dev, tmp_stat.st_ino]
    owner = (tmp_stat.st_uid, tmp_stat.st_gid)
    try:
        run_as(owner)
        mounts = mount_points()
    except OSError as exc:
        return f"cannot check mounts or owner: {exc}", [], None
    if any(m == row["real_tmp"] or m.startswith(row["real_tmp"] + os.sep) for m in mounts):
        return "a mount point is inside tmp", [], None
    try:
        newest, repos, problems = scan_tmp(tmp)
    except OSError as exc:
        return f"unreadable: {exc}", [], None
    row["idle_days"] = round((now - newest) / 86400, 1)
    if now - newest < idle_days * 86400:
        return f"changed {row['idle_days']} days ago", [], None
    if problems:
        return problems[0], [], None
    if referenced(texts, job, sid):
        return "live process reference", [], None
    return None, repos, owner


def judge(job, texts, verified, idle_days, now, recheck=None):
    """Return the plan row for one job folder. action is "delete" or "keep".

    recheck is a function that reads the live processes again. With it (the delete-time call), the
    cheap checks run once more after the slow ones, so a pin, a new file, a mount or a new process
    that appeared while git and du were running is seen.
    """
    jobs_dir, job_id = os.path.split(job)
    home = jobs_dir.rsplit(os.sep + ".claude" + os.sep + "jobs", 1)[0]
    tmp = os.path.join(job, "tmp")
    row = {"job": job, "tmp": tmp, "id": job_id, "owner": os.path.basename(home), "repos": []}

    def keep(reason):
        row.update(action="keep", reason=reason)
        return row

    why, repos, owner = cheap_checks(job, row, texts, idle_days, now)
    if why:
        return keep(why)
    found = repo_problems(repos, tmp, verified, owner)
    if found:
        row["repos"] = found
        return keep("repo check")
    try:
        row["bytes"] = size_bytes(tmp)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        return keep(f"cannot size tmp: {exc}")
    if recheck is not None:
        again = {}
        why, _, _ = cheap_checks(job, again, recheck(), idle_days, time.time())
        if why:
            return keep(f"{why} (changed during the check)")
        if again["tmp_id"] != row["tmp_id"] or again["real_tmp"] != row["real_tmp"]:
            return keep("tmp was replaced during the check")
    row.update(action="delete", reason="done, idle, clean")
    return row


def open_without_symlinks(path):
    """Open a folder by its real path, refusing a symlink at any step. Return the handle."""
    fd = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in [p for p in path.split("/") if p]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = child
    except OSError:
        os.close(fd)
        raise
    return fd


def clear_tmp(real_tmp, ident):
    """Delete everything inside tmp/, never tmp/ itself. ident is (device, inode) of the folder the checks saw."""
    fd = open_without_symlinks(real_tmp)
    try:
        info = os.fstat(fd)
        if [info.st_dev, info.st_ino] != list(ident):
            raise OSError("tmp was replaced after the check")
        failed, first = 0, None
        for name in os.listdir(fd):
            try:
                if stat.S_ISDIR(os.stat(name, dir_fd=fd, follow_symlinks=False).st_mode):
                    shutil.rmtree(name, dir_fd=fd)
                else:
                    os.unlink(name, dir_fd=fd)
            except OSError as exc:
                failed += 1
                first = first or exc
        if failed:
            raise OSError(f"{failed} entries not deleted, first: {first}")
    finally:
        os.close(fd)


# ---------------------------------------------------------------- plan and run

def find_jobs(jobs_glob):
    jobs = []
    for jobs_dir in sorted(glob.glob(jobs_glob)):
        if os.path.islink(jobs_dir) or not os.path.isdir(jobs_dir):
            continue
        for name in sorted(os.listdir(jobs_dir)):
            job = os.path.join(jobs_dir, name)
            if os.path.isdir(job) and not os.path.islink(job):
                jobs.append(job)
    return jobs


def build_plan(jobs, verified, idle_days):
    texts = live_references()
    now = time.time()
    return [judge(job, texts, verified, idle_days, now) for job in jobs]


def write_manifest(log_dir, rows):
    os.makedirs(log_dir, mode=0o750, exist_ok=True)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    manifest = os.path.join(log_dir, f"{stamp}.jsonl")
    fd = os.open(manifest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
    try:
        with os.fdopen(fd, "w") as fh:
            for row in rows:
                fh.write(json.dumps({"plan": row}) + "\n")
            for row in rows:
                if row["action"] == "keep":
                    fh.write(json.dumps({"job": row["job"], "result": f"kept: {row['reason']}"}) + "\n")
    except OSError:
        try:
            os.unlink(manifest)
        except OSError:
            pass
        raise
    return manifest


class Recorder:
    """Append result lines to the manifest. A failed write clears ok, and the run then stops."""

    def __init__(self, fh):
        self.fh = fh
        self.ok = True

    def __call__(self, line):
        try:
            self.fh.write(json.dumps(line) + "\n")
            self.fh.flush()
        except (OSError, ValueError) as exc:
            if self.ok:
                say(f"WARNING: cannot add results to the manifest: {exc}")
            self.ok = False


def run_deletes(rows, verified, idle_days, record):
    """Delete the planned jobs, judging each one again first. Return (deleted, kept, failed, bytes)."""
    done = skipped = failed = freed = 0
    todo = [r for r in rows if r["action"] == "delete"]
    for index, row in enumerate(todo):
        job = row["job"]
        if not record.ok:
            failed += 1
            say(f"STOPPED before {job}: the manifest cannot record results. Later jobs were not touched.")
            break
        try:
            # Read the processes first: the file and git checks must be the last checks before the delete.
            now_row = judge(job, live_references(), verified, idle_days, time.time(), recheck=live_references)
            if now_row["action"] != "delete":
                skipped += 1
                record({"job": job, "result": f"kept: {now_row['reason']} at delete time"})
                continue
            if now_row["tmp_id"] != row["tmp_id"] or now_row["real_tmp"] != row["real_tmp"]:
                skipped += 1
                record({"job": job, "result": "kept: the folder is not the one planned, at delete time"})
                continue
            clear_tmp(now_row["real_tmp"], now_row["tmp_id"])
            done += 1
            freed += now_row["bytes"]
            record({"job": job, "bytes": now_row["bytes"], "result": "deleted"})
        except OSError as exc:
            failed += 1
            say(f"FAILED {job}: {exc}")
            record({"job": job, "result": f"FAILED: {exc}"})
        except (Abort, subprocess.SubprocessError, KeyboardInterrupt) as exc:
            failed += 1
            say(f"INTERRUPTED at {job}: {exc!r}. It may be partly deleted; later jobs were not touched.")
            record({"job": job, "result": f"FAILED: interrupted {exc!r}"})
            for rest in todo[index + 1:]:
                skipped += 1
                record({"job": rest["job"], "result": "kept: the run stopped before this job"})
            break
    return done, skipped, failed, freed


def interrupted(signum, frame):
    raise KeyboardInterrupt(f"signal {signum}")


def read_lines(path, what):
    try:
        with open(path, encoding="utf-8") as fh:
            return [line.strip() for line in fh if line.strip() and not line.lstrip().startswith("#")]
    except OSError as exc:
        raise ValueError(f"cannot read the {what} file: {exc}") from exc


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--execute", action="store_true", help="delete; without it this is a dry run")
    p.add_argument("--list", action="store_true", help="dry run: print every plan row to stdout as JSON lines, and the report to stderr")
    p.add_argument("--max-jobs", type=int, help="--execute aborts above this many planned jobs (required with --execute)")
    p.add_argument("--max-gb", type=float, help="--execute aborts above this planned size (required with --execute)")
    p.add_argument("--only", metavar="FILE", help="only judge the job folders listed in FILE, one per line")
    p.add_argument("--verified-heads", metavar="FILE", help="FILE lists commit ids (one per line) that are known to be merged upstream")
    p.add_argument("--jobs-glob", default=DEFAULT_JOBS_GLOB, help="where the jobs folders are; anything but the default is for tests")
    p.add_argument("--log-dir", default=DEFAULT_LOG_DIR, help="folder for the manifests")
    return p.parse_args()


def usage_problem(args):
    if args.execute and args.list:
        return "--list is for a dry run; do not pass it with --execute"
    if args.execute and (args.max_jobs is None or args.max_gb is None):
        return "--execute needs --max-jobs and --max-gb, the limits the owner approved"
    if (args.max_jobs is None) != (args.max_gb is None):
        return "give --max-jobs and --max-gb together"
    if args.jobs_glob == DEFAULT_JOBS_GLOB and os.geteuid() != 0:
        return "run as root, or it cannot read every account or see every process"
    if not os.path.isdir("/proc/self"):
        return "needs /proc (Linux)"
    if sys.version_info < (3, 11):
        return "needs Python 3.11 or newer, for a symlink-safe delete"
    return None


def main():
    args = parse_args()
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.stderr.reconfigure(errors="backslashreplace")
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    problem = usage_problem(args)
    verified = set()
    jobs = None
    if not problem:
        try:
            if args.verified_heads:
                verified = set(read_lines(args.verified_heads, "verified-heads"))
                bad = [line for line in verified if not SHA.match(line)]
                if bad:
                    problem = f"--verified-heads has a line that is not a commit id: {bad[0][:60]}"
            jobs = find_jobs(args.jobs_glob)
            if args.only and not problem:
                wanted = [os.path.normpath(line) for line in read_lines(args.only, "--only")]
                unknown = [w for w in wanted if w not in jobs]
                if unknown:
                    problem = f"--only names something that is not a job folder: {unknown[0]}"
                jobs = [j for j in jobs if j in set(wanted)]
        except ValueError as exc:
            problem = str(exc)
    if problem:
        say(f"USAGE: {problem}")
        return 2
    report = sys.stderr if args.list else sys.stdout
    try:
        rows = build_plan(jobs, verified, IDLE_DAYS)
    except (Abort, OSError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        say(f"ABORT: {exc!r}. Nothing deleted.", report)
        return 1
    delete = [r for r in rows if r["action"] == "delete"]
    kept = [r for r in rows if r["action"] == "keep"]
    total = sum(r.get("bytes", 0) for r in delete)
    over = args.max_jobs is not None and (
        len(delete) > args.max_jobs or total > args.max_gb * 1073741824)
    reasons = {}
    for r in kept:
        key = r["reason"].split(" ")[0] if r["reason"] != "repo check" else "repo-check"
        reasons[key] = reasons.get(key, 0) + 1
    say(f"jobs looked at: {len(rows)}; kept {len(kept)} {reasons}", report)
    for r in kept:
        if r["reason"] == "repo check":
            say(f"  KEPT {r['job']} [{r.get('name', '')}]: "
                + "; ".join(f"{p['repo'].split('/tmp/', 1)[-1]}: {p['problem']}" for p in r["repos"][:4]), report)
    say(f"plan total: {len(delete)} jobs, {total / 1073741824:.1f} GB"
        + (f" (limits: {args.max_jobs} jobs, {args.max_gb:g} GB)" if args.max_jobs is not None else ""), report)
    say("largest:", report)
    for r in sorted(delete, key=lambda r: -r["bytes"])[:15]:
        say(f"  {r['bytes'] / 1048576:8.0f} MB  {r['job']} [{r.get('name', '')}]", report)
    if args.list:
        try:
            for r in rows:
                sys.stdout.write(json.dumps(r) + "\n")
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
        manifest = write_manifest(args.log_dir, rows)
        record = Recorder(open(manifest, "a", buffering=1))
    except OSError as exc:
        say(f"ABORT: cannot write the manifest: {exc}. Nothing deleted.")
        return 1
    say(f"manifest: {manifest}")
    done, skipped, failed, freed = run_deletes(rows, verified, IDLE_DAYS, record)
    try:
        record({"summary": {"deleted": done, "kept": len(kept) + skipped, "failed": failed,
                            "gb_freed": round(freed / 1073741824, 1)}})
        say(f"deleted {done} ({freed / 1073741824:.1f} GB), kept {skipped} that changed since planning, failed {failed}")
    except KeyboardInterrupt:
        return 3  # a signal while the summary was written: the deletes above already ran
    return 3 if failed or not record.ok else 0


if __name__ == "__main__":
    code = main()
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except OSError:
        pass
    os._exit(code)
