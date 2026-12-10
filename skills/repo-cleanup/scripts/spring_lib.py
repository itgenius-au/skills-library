"""Shared checks for repo-cleanup's spring-clean worktree scripts (stdlib only).

Every check here fails closed: a git error raises GitError, a liveness check that cannot run
raises LivenessError, and a protect list that cannot be read raises ValueError. Callers turn
those into UNKNOWN or KEEP, never into a clean verdict.
"""
import json
import os
import re
import subprocess

TSV_COLUMNS = ["repo", "repo_dir", "path", "branch", "verdict", "live", "fresh", "dirty", "locked",
               "upstream", "ahead", "ancestor", "pr", "lines", "age_days", "ignored", "head",
               "default", "note"]

# Ignored paths that the pre-remove gate (SKILL.md) hides: interpreter and test caches only.
# Everything else that is ignored (build/, dist/, .cache ...) is data: it can hold the only copy.
CACHE_RE = re.compile(
    r"(^|/)(node_modules|\.venv|venv|__pycache__|\.pytest_cache|\.mypy_cache|\.ruff_cache)(/|$)")

SEQUENCER = ("rebase-merge", "rebase-apply", "sequencer", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD",
             "BISECT_LOG")
USER_SESSION_MANAGERS = {"systemd", "(sd-pam)", "gpg-agent"}   # comm names; see process_table
# gpg-agent is exempt only when its cwd is known to be safe: --daemon (it changes to "/"), or
# --supervised started by our own systemd --user manager (the unit runs in the home folder).
# A foreground agent (--server, or --supervised started by hand) keeps the cwd it started in,
# which can be a worktree; it stays fail-closed.
GPG_AGENT_DAEMON_FLAGS = ("--daemon",)
KEPT_BRANCH_PREFIXES = ("sync-backup/", "backup/", "release/")
# Long-lived branches: removing their worktree is fine, deleting the branch never is.
PROTECTED_BRANCH_NAMES = {"staging", "develop", "production", "main", "master"}


class GitError(Exception):
    pass


class LivenessError(Exception):
    pass


def git(cwd, *args, ok=(0,), timeout=300, optional_locks=False, strict=False):
    """Run git in cwd. Returns (returncode, stdout). Raises GitError on any other exit code.
    strict=True also raises when git wrote anything to stderr: a warning (an unreadable folder)
    means the answer may be incomplete, so a read that decides safety must not trust it."""
    env = dict(os.environ)
    env["LC_ALL"] = "C"
    env["GIT_TERMINAL_PROMPT"] = "0"
    if not optional_locks:
        env["GIT_OPTIONAL_LOCKS"] = "0"      # a read must not rewrite another session's index
    try:
        p = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True,
                           timeout=timeout, env=env, errors="replace")
    except (OSError, subprocess.TimeoutExpired) as e:
        raise GitError("git %s: %s" % (" ".join(args[:2]), e))
    if p.returncode not in ok:
        raise GitError("git %s: exit %d: %s" % (" ".join(args[:3]), p.returncode,
                                                 (p.stderr or p.stdout).strip().splitlines()[-1:] or ""))
    if strict and (p.stderr or "").strip():
        raise GitError("git %s: warning: %s" % (" ".join(args[:2]), p.stderr.strip().splitlines()[0]))
    if strict and "\ufffd" in (p.stdout or ""):
        # a file name that is not valid UTF-8 was replaced by U+FFFD: the list cannot be trusted
        raise GitError("git %s: output holds a name that is not valid UTF-8" % " ".join(args[:2]))
    return p.returncode, p.stdout


def default_branch(repo):
    """origin's default branch as a local ref name (for example origin/main)."""
    rc, out = git(repo, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD", ok=(0, 1))
    cands = [out.strip()] if rc == 0 and out.strip() else []
    for c in cands + ["origin/main", "origin/master"]:
        rc, _ = git(repo, "rev-parse", "--verify", "--quiet", c + "^{commit}", ok=(0, 1))
        if rc == 0:
            return c
    raise GitError("cannot resolve the default branch of origin")


def list_worktrees(repo):
    """Linked worktrees of repo (the main checkout is left out). Each: path, branch, head, locked."""
    _, out = git(repo, "worktree", "list", "--porcelain")
    items, cur = [], {}
    for line in out.splitlines() + [""]:
        if line.startswith("worktree "):
            cur = {"path": line[9:], "branch": "", "head": "", "locked": False, "bare": False}
        elif line.startswith("HEAD "):
            cur["head"] = line[5:]
        elif line.startswith("branch "):
            cur["branch"] = line[7:]
        elif line.startswith("locked"):
            cur["locked"] = True
        elif line == "bare":
            cur["bare"] = True
        elif line == "" and cur:
            items.append(cur)
            cur = {}
    if not items:
        raise GitError("git worktree list printed no worktree")
    return [w for w in items[1:] if not w["bare"]]


def encode_project(path):
    """The ~/.claude/projects folder name for a cwd: every non-alphanumeric character is '-'."""
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def transcript_age(claude_dir, path, now):
    """Seconds since the newest transcript of a session started in path, or None when there is none.
    A folder or file that cannot be read raises LivenessError: it is not the same as 'no transcript'."""
    d = os.path.join(claude_dir, "projects", encode_project(path))
    try:
        os.stat(d)
    except FileNotFoundError:
        return None
    except OSError as e:
        raise LivenessError("cannot read the transcript folder %s: %s" % (d, e))
    if not os.path.isdir(d):
        return None

    def fail(e):
        raise LivenessError("cannot read the transcript folder %s: %s" % (d, e))

    newest = None
    for base, _, files in os.walk(d, onerror=fail):
        for f in files:
            if f.endswith(".jsonl"):
                try:
                    m = os.path.getmtime(os.path.join(base, f))
                except OSError as e:
                    raise LivenessError("cannot read the transcript %s: %s" % (f, e))
                newest = m if newest is None or m > newest else newest
    return None if newest is None else max(0, now - newest)


def _inside(child, parent):
    return child == parent or child.startswith(parent.rstrip("/") + "/")


def _read_proc(path):
    """A /proc text record as str. Read as bytes: a process or thread name (comm) may hold any
    bytes, and a text-mode read raises UnicodeDecodeError (not an OSError) on a non-UTF-8 name."""
    with open(path, "rb") as fh:
        return fh.read().decode("utf-8", "replace")


def _stat_fields(path):
    """The fields of a /proc stat record after the ')' that ends the process name (field 3 on)."""
    return _read_proc(path).rpartition(")")[2].split()


def _thread_state(pid, tid):
    """The one-letter state of a thread ('R', 'S', 'Z', ...), '' when it ended, None when unreadable."""
    try:
        return (_stat_fields("/proc/%s/task/%s/stat" % (pid, tid)) or ["?"])[0]
    except (FileNotFoundError, ProcessLookupError):
        return ""
    except OSError:
        return None


def _thread_cwds(pid):
    """(cwds, unsure) for the live threads of pid. A process whose main thread exited has no
    readable /proc/<pid>/cwd while its other threads still run, and threads can have their own
    cwd (unshare(CLONE_FS)), so every live thread's cwd counts. unsure is True when the task list
    or a live thread's cwd could not be read."""
    try:
        tids = os.listdir("/proc/%s/task" % pid)
    except (FileNotFoundError, ProcessLookupError):
        return [], False
    except OSError:
        return [], True
    cwds, unsure = [], False
    for tid in tids:
        state = _thread_state(pid, tid)
        if state == "" or state in ("Z", "X"):
            continue              # this thread ended
        if state is None:
            unsure = True
            continue
        try:
            c = os.readlink("/proc/%s/task/%s/cwd" % (pid, tid))
        except (FileNotFoundError, ProcessLookupError):
            if _thread_state(pid, tid) in ("", "Z", "X"):
                continue          # it ended while we read it
            unsure = True
            continue
        except OSError:
            unsure = True
            continue
        if c not in cwds:
            cwds.append(c)
    return cwds, unsure


def _exited(pid):
    """True when pid is gone, or every thread of it is a zombie or dead (it only awaits its
    parent's wait()). A zombie main thread with live worker threads is NOT exited. Anything
    unreadable counts as not exited."""
    if not os.path.exists("/proc/%s" % pid):
        return True
    try:
        tids = os.listdir("/proc/%s/task" % pid)
    except (FileNotFoundError, ProcessLookupError):
        return not os.path.exists("/proc/%s" % pid)
    except OSError:
        return False
    for tid in tids:
        state = _thread_state(pid, tid)
        if state is None or state not in ("", "Z", "X"):
            return False
    return True


PF_KTHREAD = 0x00200000


def _is_kernel_thread(pid):
    """True when /proc/<pid>/stat carries the kernel-thread flag. Unreadable reads as False."""
    try:
        fields = _stat_fields("/proc/%s/stat" % pid)
        return bool(int(fields[6]) & PF_KTHREAD)     # field 9 of stat: flags (fields here start at 3)
    except (OSError, ValueError, IndexError):
        return False


def _started_by_user_manager(pid):
    """True when pid's parent is our own systemd --user manager. Unreadable reads as False."""
    try:
        ppid = _stat_fields("/proc/%s/stat" % pid)[1]
        if os.stat("/proc/%s" % ppid).st_uid != os.getuid():
            return False
        if _read_proc("/proc/%s/comm" % ppid).strip() != "systemd":
            return False
        return "--user" in _read_proc("/proc/%s/cmdline" % ppid).split("\0")
    except (OSError, IndexError):
        return False


def _gpg_agent_cwd_is_safe(pid, cmd):
    args = cmd.split()
    if any(a in GPG_AGENT_DAEMON_FLAGS for a in args):
        return True
    return "--supervised" in args and _started_by_user_manager(pid)


_ENDED = object()


def _cwd_after_retry(pid, tries=4, wait=0.25):
    """The cwd of pid once it reads, _ENDED when the process is gone, or None when it is still
    there and still unreadable after tries * wait seconds."""
    import time
    for _ in range(tries):
        time.sleep(wait)
        if not os.path.exists("/proc/%s" % pid) or _exited(pid):
            return _ENDED
        try:
            return os.readlink("/proc/%s/cwd" % pid)
        except (FileNotFoundError, ProcessLookupError):
            if not os.path.exists("/proc/%s" % pid):
                return _ENDED
        except OSError:
            pass
    return None


def process_table():
    """[(pid, cwd or '', command line)] for every process we can see. Raises LivenessError on
    any error in the scan: a partial table would read as 'nothing is using this folder'."""
    me = os.getpid()
    rows = []
    if os.path.isdir("/proc/self"):
        try:
            names = os.listdir("/proc")
        except OSError as e:
            raise LivenessError("cannot list /proc: %s" % e)
        for name in names:
            if not name.isdigit() or int(name) == me:
                continue
            try:
                with open("/proc/%s/cmdline" % name, "rb") as fh:
                    cmd = fh.read().replace(b"\0", b" ").decode("utf-8", "replace")
            except (FileNotFoundError, ProcessLookupError) as e:
                if not os.path.exists("/proc/%s" % name):
                    continue      # the process really ended during the scan
                raise LivenessError("cannot read /proc/%s/cmdline of a live process: %s" % (name, e))
            except OSError as e:
                raise LivenessError("cannot read /proc/%s/cmdline: %s" % (name, e))
            if not cmd and _is_kernel_thread(name):
                continue          # a kernel thread (kthreadd and its children) has no cwd of its own
            try:
                cwd = os.readlink("/proc/%s/cwd" % name)
                # Threads can have their own cwd (unshare(CLONE_FS)): add any live thread that
                # works somewhere else than the main thread.
                rows.extend((int(name), c, cmd) for c in _thread_cwds(name)[0] if c != cwd)
            except OSError as e:
                if isinstance(e, (FileNotFoundError, ProcessLookupError)) and not os.path.exists("/proc/%s" % name):
                    continue      # the process really ended during the scan
                # ENOENT also happens for a live process whose main thread exited while worker
                # threads run on, so look at each thread's cwd before giving up.
                missing = isinstance(e, (FileNotFoundError, ProcessLookupError))
                cwds, unsure = _thread_cwds(name) if missing else ([], True)
                if cwds and not unsure:
                    rows.extend((int(name), c, cmd) for c in cwds)
                    continue
                if not cwds and not unsure and missing and _exited(name):
                    continue      # every thread ended (or is a zombie) between the reads and now
                cwd = None
                if cwd is None:
                    try:
                        owner = os.stat("/proc/%s" % name).st_uid
                    except (FileNotFoundError, ProcessLookupError):
                        continue
                    except OSError as e2:
                        raise LivenessError("cannot stat /proc/%s: %s" % (name, e2))
                    if owner == os.getuid():
                        # Our own process with a cwd we cannot read could be working in the folder.
                        # The known exceptions: the per-user session manager (systemd --user and
                        # its sd-pam helper) and a gpg-agent whose cwd is known to be safe (see
                        # GPG_AGENT_DAEMON_FLAGS) are not dumpable, so their cwd reads EACCES, and
                        # they never run in a worktree.
                        try:
                            comm = _read_proc("/proc/%s/comm" % name).strip()
                        except OSError:
                            comm = ""
                        exempt = comm in USER_SESSION_MANAGERS and (
                            comm != "gpg-agent" or _gpg_agent_cwd_is_safe(name, cmd))
                        if not exempt:
                            if missing and _exited(name):
                                continue      # it ended while we were reading its comm
                            # A setuid helper (snap-confine, for example) reads EACCES for a moment
                            # before it execs into a normal process. Look again for about a second:
                            # skip it only when it ended, take its cwd when it becomes readable.
                            again = _cwd_after_retry(name)
                            if again is _ENDED:
                                continue
                            if again is not None:
                                # The helper may have exec'd into the real worker while we waited:
                                # the cwd is the worker's now, so read its command line again.
                                try:
                                    cmd = _read_proc("/proc/%s/cmdline" % name).replace("\0", " ")
                                except (FileNotFoundError, ProcessLookupError) as e3:
                                    if not os.path.exists("/proc/%s" % name):
                                        continue      # it ended after the cwd read
                                    raise LivenessError("cannot read /proc/%s/cmdline again: %s" % (name, e3))
                                except OSError as e3:
                                    raise LivenessError("cannot read /proc/%s/cmdline again: %s" % (name, e3))
                                rows.append((int(name), again, cmd))
                                rows.extend((int(name), c, cmd) for c in _thread_cwds(name)[0] if c != again)
                                continue
                            raise LivenessError("cannot read the cwd of our own process %s (%s): %s"
                                                % (name, comm or "?", e))
                        # An exempt session manager falls through: its cwd stays unknown, but its
                        # command line can still name a worktree (gpg-agent --homedir <worktree>).
                    cwd = ""      # cwd not readable (another user's, or an exempt manager); the command line still is
                    rows.extend((int(name), c, cmd) for c in cwds)   # any thread cwd that did read
            rows.append((int(name), cwd, cmd))
        return rows
    try:
        ps = subprocess.run(["ps", "-axo", "pid=,args="], capture_output=True, text=True, timeout=60)
        lsof = subprocess.run(["lsof", "-a", "-d", "cwd", "-Fpn"], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise LivenessError("cannot list processes: %s" % e)
    if ps.returncode != 0 or lsof.returncode != 0 or not lsof.stdout:
        raise LivenessError("ps or lsof failed (exit %d, %d) or gave no process list" % (ps.returncode, lsof.returncode))
    cwds, pid = {}, None
    for line in lsof.stdout.splitlines():
        if line.startswith("p"):
            pid = int(line[1:]) if line[1:].isdigit() else None
        elif line.startswith("n") and pid is not None:
            cwds[pid] = line[1:]
    for line in ps.stdout.splitlines():
        parts = line.strip().split(None, 1)
        if parts and parts[0].isdigit() and int(parts[0]) != me:
            rows.append((int(parts[0]), cwds.get(int(parts[0]), ""), parts[1] if len(parts) > 1 else ""))
    return rows


def processes_on(path, table):
    """Pids whose cwd is inside path, or whose command line names it."""
    real = os.path.realpath(path)
    hits = []
    for pid, cwd, cmd in table:
        if (cwd and (_inside(cwd, path) or _inside(cwd, real))) or path in cmd or real in cmd:
            hits.append(pid)
    return hits


def load_protect(path):
    """Paths of live sessions. Accepts sweep_sessions.py --json output, a JSON list of paths,
    or plain text with one absolute path per line. Returns (set of paths, warnings)."""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    paths, warnings = set(), []
    stripped = text.strip()
    if not stripped:
        raise ValueError("protect list is empty: the session sweep printed nothing; pass [] only on purpose")
    if stripped[:1] in ("[", "{"):
        try:
            data = json.loads(stripped)
        except ValueError as e:
            raise ValueError("protect list is not valid JSON: %s" % e)
        if not isinstance(data, list):
            raise ValueError("protect list JSON must be a list")
        for row in data:
            if isinstance(row, str):
                found = [row]
            elif isinstance(row, dict):
                found = [row.get(k) for k in ("cwd", "worktree") if row.get(k)]
                if not found:
                    warnings.append("session %r has no cwd or worktree: it cannot be protected by path"
                                    % (row.get("name") or row.get("session_id") or "?"))
            else:
                raise ValueError("protect list row is not a path or a session record")
            for p in found:
                if not isinstance(p, str) or not os.path.isabs(p):
                    raise ValueError("protect list path is not absolute: %r" % (p,))
                paths.add(p)
    else:
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if not os.path.isabs(line):
                raise ValueError("protect list line is not an absolute path: %r" % line[:80])
            paths.add(line)
    return {p.rstrip("/") or "/" for p in paths} | {os.path.realpath(p) for p in paths}, warnings


def is_protected(wt, protect):
    real = os.path.realpath(wt)
    return any(_inside(p, wt) or _inside(p, real) for p in protect)


def dirty_entries(wt):
    _, out = git(wt, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none", strict=True)
    return [l for l in out.splitlines() if l.strip()]


def hidden_files(wt):
    """Files marked skip-worktree or assume-unchanged: git status hides edits to them."""
    _, out = git(wt, "ls-files", "-v", strict=True)
    return [l[2:] for l in out.splitlines() if l[:1] == "S" or l[:1].islower()]


def ignored_data(wt):
    """Ignored paths that are not regenerable caches. git worktree remove deletes them."""
    _, out = git(wt, "status", "--porcelain", "--ignored=traditional", "--untracked-files=all",
                  "--ignore-submodules=none", strict=True)
    paths = [l[3:] for l in out.splitlines() if l.startswith("!! ")]
    return [p for p in paths if not CACHE_RE.search(p.rstrip("/")) and not CACHE_RE.search(p)]


def sequencer_state(wt):
    _, out = git(wt, "rev-parse", "--absolute-git-dir")
    gd = out.strip()
    if not gd or not os.path.isdir(gd):
        raise GitError("cannot find the git dir of %s" % wt)
    return [s for s in SEQUENCER if os.path.exists(os.path.join(gd, s))]


def head_sha(wt):
    _, out = git(wt, "rev-parse", "--verify", "HEAD^{commit}")
    sha = out.strip()
    if not re.fullmatch(r"[0-9a-f]{40,64}", sha):
        raise GitError("HEAD is not a commit id: %r" % sha[:20])
    return sha


def is_ancestor(wt, ref, of):
    rc, _ = git(wt, "merge-base", "--is-ancestor", ref, of, ok=(0, 1))
    return rc == 0


ORIGIN_PREFIX = "refs/remotes/origin/"


def remote_refs_containing(wt, ref="HEAD"):
    """origin's remote-tracking refs (full names) that contain ref, without origin/HEAD.
    Another remote (a fork, a local mirror) is not proof that the work is kept."""
    _, out = git(wt, "branch", "-r", "--contains", ref, "--format=%(refname)")
    return [r for r in out.split() if r.startswith(ORIGIN_PREFIX) and r != ORIGIN_PREFIX + "HEAD"]


def created_age(wt, now):
    """Seconds since `git worktree add` wrote this worktree's .git file."""
    return max(0, now - os.path.getmtime(os.path.join(wt, ".git")))


def commit_age(wt, ref, now):
    _, ct = git(wt, "log", "-1", "--format=%ct", ref)
    return max(0, now - int(ct.strip()))


def parse_lines_verdict(rc, output):
    """Verdict of added-lines-check.sh for one ref: landed, MISSING, UNVERIFIED or ERROR.
    'landed' needs BOTH exit 0 and the word; anything unexpected is ERROR."""
    m = re.search(r"verdict ([A-Za-z]+)", output or "")
    word = m.group(1) if m else ""
    if rc == 0 and word == "landed":
        return "landed"
    if rc == 1 and word in ("MISSING", "UNVERIFIED"):
        return word
    return "ERROR"


def run_lines_check(script, wt, base):
    try:
        p = subprocess.run(["bash", script, "--repo", wt, "--base", base, "HEAD"],
                           capture_output=True, text=True, timeout=1800, errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return "ERROR"
    return parse_lines_verdict(p.returncode, p.stdout)


def default_lines_check():
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.normpath(os.path.join(here, "added-lines-check.sh"))


def clean_field(value):
    """A value safe for one TSV cell."""
    return re.sub(r"[\t\r\n]+", " ", str(value))
