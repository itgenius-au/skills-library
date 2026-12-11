#!/usr/bin/env python3
"""Remove leftover git worktrees under <home>/projects/**/.claude/worktrees/ on the shared VM, run by hand.

Default is a dry run. It removes only with --execute. Run the plan and the removal as root:
    sudo -n python3 -I /path/to/worktrees_sweep.py --list > plan.jsonl
    sudo -n python3 -I /path/to/worktrees_sweep.py --execute --max-items N --max-gb G [--verified-heads heads.txt]
The GitHub step runs as a normal user with `gh` signed in (it refuses root):
    python3 -I /path/to/worktrees_sweep.py --github-check plan.jsonl --heads-out heads.txt

It finds candidates itself: every repo that has a .claude/worktrees folder under /home/*/projects,
and in it every linked worktree that `git worktree list --porcelain` names, run as the repo's owner.
A folder in .claude/worktrees that git does not list is reported and kept.

A worktree is removed only when ALL of these hold, checked at plan time AND again right before
each removal:
    it is a registered linked worktree of that repo (.git is a file whose gitdir points into the
    repo's .git/worktrees and back), its path is canonical and not a symlink, and the worktree and
    the repo have the same owner, who is not root;
    no live process names it (cwd, root, exe, open files, mapped files, command line, environment);
    nothing under it is a mount point or on another filesystem, and all of it can be read;
    it is idle 7+ days: the newest mtime and ctime under it, and the last commit or checkout
    (HEAD and logs/HEAD in its admin folder), are older than 7 days. Rebuildable folders (.venv,
    node_modules, __pycache__, caches, build output) are skipped, because deleting a shared uv
    cache changes the ctime of every venv file hard-linked to it;
    it has no submodules, and its git config names no program that runs on files (a filter), no
    include and no core.worktree;
    `git status --porcelain --ignored --untracked-files=all` shows no tracked change, no untracked
    file, and ignored entries only inside rebuildable folders; no assume-unchanged or
    skip-worktree flag hides a change;
    every commit of HEAD is on a remote (`git rev-list -n1 HEAD --not --remotes` prints nothing),
    or HEAD is in --verified-heads (written by --github-check: a merged pull request from the
    worktree's branch whose head is exactly HEAD);
    it is not locked, or its lock reason holds one "keep until YYYY-MM-DD [HH:MM] UTC" time that
    has passed (the worktree is unlocked first, and locked again if the removal fails);
    no stash entry was made on its branch or on its HEAD commit, and no merge, rebase,
    cherry-pick, revert or bisect is in progress in it.

"On a remote" means a remote-tracking ref in the repo: nothing in the root run asks the network.

Git always runs as the owner (never as root), with a clean environment, GIT_OPTIONAL_LOCKS=0 and
`git --no-optional-locks -c safe.directory=* -c core.fsmonitor=false`, so a check writes nothing.
The removal is `git worktree remove <path>` with no --force: git itself refuses a worktree that
has changes, and the branch is kept.

An --execute run writes a manifest under /var/log/claude-vm-tmp-sweep/ before the first removal:
one plan line per worktree, then one result line per worktree (removed, kept: <reason>, or
FAILED: <error>), then a summary line. The sizes are `du` sizes: a venv that shares hard links
with a home uv cache frees much less than its `du` size.

Exit codes:
    0  dry run finished, every planned worktree was handled, or --github-check finished
    1  ABORT: a check failed, the manifest cannot be written, the plan is over a limit, or
       --github-check cannot use gh. Nothing was removed
    2  usage error. Nothing was removed
    3  ran, but some removals failed or the run was interrupted
"""
import argparse
import datetime
import importlib.util
import json
import os
import re
import signal
import stat
import subprocess
import sys
import time


def _load(name):
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


unpushed = _load("jobs_unpushed")  # GitHub URL parsing; it loads jobs_sweep.py
sweep = unpushed.sweep             # live processes, git as the owner, mounts

Abort = sweep.Abort
say = sweep.say
DEFAULT_PROJECTS_GLOB = "/home/*/projects"
DEFAULT_LOG_DIR = "/var/log/claude-vm-tmp-sweep"
IDLE_DAYS = 7
GH_TIMEOUT = 60
REBUILD = {"node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
           "dist", "build", ".next", ".turbo", ".cache", "coverage", ".tox", ".parcel-cache", "target",
           ".coverage"}
WALK_SKIP = REBUILD | {".git"}
IN_PROGRESS = ("sequencer", "rebase-merge", "rebase-apply", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD",
               "BISECT_LOG")
KEEP_UNTIL = re.compile(r"keep until (\d{4}-\d{2}-\d{2})(?:[ T](\d{2}:\d{2}))? ?UTC(?![\w:+-])", re.I)


# ---------------------------------------------------------------- discovery

def find_repos(projects_glob):
    """Return [repo folder] for every <repo>/.claude/worktrees folder under the projects folders."""
    import glob
    repos = []
    for top in sorted(glob.glob(projects_glob)):
        if os.path.islink(top) or not os.path.isdir(top):
            continue
        for root, dirs, _files in os.walk(top):
            dirs[:] = sorted(d for d in dirs if d not in WALK_SKIP)
            if os.path.basename(root) == ".claude":
                if "worktrees" in dirs:
                    wt = os.path.join(root, "worktrees")
                    if not os.path.islink(wt):
                        repos.append(os.path.dirname(root))
                dirs[:] = []  # never walk into a worktree or the rest of .claude
    return repos


def owner_of(path):
    st = os.lstat(path)
    return (st.st_uid, st.st_gid)


def list_worktrees(repo, owner):
    """Return {path: {"head", "branch", "locked"}} from `git worktree list --porcelain -z`."""
    out = sweep.git(["worktree", "list", "--porcelain", "-z"], repo, owner)
    found, cur = {}, None
    for field in out.split("\0"):
        if not field:
            cur = None
            continue
        key, _, value = field.partition(" ")
        if key == "worktree":
            cur = found.setdefault(value, {"head": None, "branch": None, "locked": None})
        elif cur is None:
            continue
        elif key == "HEAD":
            cur["head"] = value
        elif key == "branch":
            cur["branch"] = value
        elif key == "locked":
            cur["locked"] = value
    return found


def candidates(repos):
    """Return [(repo, worktree path)] plus [(repo, path, reason)] for folders git does not list."""
    found, odd = [], []
    for repo in repos:
        base = os.path.join(repo, ".claude", "worktrees")
        try:
            names = sorted(os.listdir(base))
        except OSError as exc:
            odd.append((repo, base, f"unreadable: {exc}"))
            continue
        try:
            owner = owner_of(repo)
            sweep.run_as(owner)
            listed = list_worktrees(repo, owner)
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            for name in names:
                odd.append((repo, os.path.join(base, name), f"check failed: {exc}"))
            continue
        for name in names:
            path = os.path.join(base, name)
            if path in listed:
                found.append((repo, path))
            else:
                odd.append((repo, path, "not a registered linked worktree"))
    return found, odd


# ---------------------------------------------------------------- one worktree

def admin_dir(path, repo, owner):
    """Return (the worktree's admin folder in the repo, None) or (None, why it must be kept)."""
    if os.path.islink(path) or not os.path.isdir(path):
        return None, "gone or not a folder"
    if os.path.realpath(path) != path:
        return None, "path is not canonical"
    dotgit = os.path.join(path, ".git")
    if os.path.islink(dotgit) or not os.path.isfile(dotgit):
        return None, "not a linked worktree (.git is not a file)"
    try:
        with open(dotgit, encoding="utf-8", errors="replace") as fh:
            line = fh.read().strip()
        if not line.startswith("gitdir:"):
            return None, "unreadable gitfile"
        gitdir = os.path.realpath(os.path.join(path, line.split(":", 1)[1].strip()))
        common = os.path.realpath(os.path.join(repo, sweep.git(["rev-parse", "--git-common-dir"], repo, owner)))
        if os.path.dirname(gitdir) != os.path.join(common, "worktrees"):
            return None, "its gitdir is not in this repo's worktrees"
        with open(os.path.join(gitdir, "gitdir"), encoding="utf-8") as fh:
            back = os.path.realpath(fh.read().strip())
        if back != dotgit:
            return None, "the repo does not point back at this worktree"
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        return None, f"check failed: {exc}"
    return gitdir, None


def newest_change(path, gitdir):
    """Return (newest mtime/ctime under path, skipping rebuildable folders, and newest commit or checkout; problem or None).

    In the admin folder only HEAD and logs/HEAD count: any git command run there by another tool
    creates and removes a lock file, which moves the folder's own mtime without any work.
    """
    device = os.lstat(path).st_dev
    problems = []
    newest = 0.0
    st = os.lstat(path)
    newest = max(newest, st.st_mtime, st.st_ctime)
    for root, dirs, files in os.walk(path, onerror=lambda exc: problems.append(f"unreadable: {exc}")):
        keep = []
        for name in dirs + files:
            full = os.path.join(root, name)
            try:
                st = os.lstat(full)
            except OSError as exc:
                problems.append(f"unreadable: {exc}")
                continue
            if st.st_dev != device:
                problems.append(f"another filesystem: {full}")
                continue
            if name in dirs and name in REBUILD:
                continue  # hard-link ctime churn in venvs and caches is not activity
            newest = max(newest, st.st_mtime, st.st_ctime)
            if name in dirs:
                keep.append(name)
        dirs[:] = keep
    for name in ("HEAD", os.path.join("logs", "HEAD")):  # after the walk: a commit made during it still counts
        try:
            newest = max(newest, os.lstat(os.path.join(gitdir, name)).st_mtime)
        except FileNotFoundError:
            pass
    return newest, (problems[0] if problems else None)


def lock_state(gitdir, now):
    """Return (None, "") if unlocked, ("expired", reason) for a passed keep-until time, else (why kept, reason)."""
    lockfile = os.path.join(gitdir, "locked")
    if not os.path.lexists(lockfile):
        return None, ""
    try:
        with open(lockfile, encoding="utf-8", errors="replace") as fh:
            reason = fh.read().strip()
    except OSError as exc:
        return f"locked, reason unreadable: {exc}", ""
    times = KEEP_UNTIL.findall(reason)
    if len(times) != 1 or len(re.findall(r"keep\s+until", reason, re.I)) != 1:
        return f"locked: {reason[:80] or 'no reason'}", reason
    day, hhmm = times[0]
    try:
        until = datetime.datetime.strptime(f"{day} {hhmm or '00:00'}", "%Y-%m-%d %H:%M").replace(
            tzinfo=datetime.timezone.utc)
    except ValueError:
        return f"locked, keep-until time not a real date: {reason[:80]}", reason
    if until.timestamp() >= now:
        return f"locked until {day} {hhmm or '00:00'} UTC", reason
    return "expired", reason


def status_problem(path, owner):
    out = sweep.git(["status", "--porcelain", "-z", "--ignored", "--untracked-files=all", "--ignore-submodules=none"],
                    path, owner)
    for entry in out.split("\0"):
        if not entry:
            continue
        code, rel = entry[:2], entry[3:]
        if code != "!!":
            return "has changes or untracked files"
        folders = rel.split("/")[:-1]  # "a/build" -> [a] (a file named build is not a folder); "a/b/" -> [a, b]
        if not set(folders) & REBUILD:
            return f"ignored file outside rebuildable folders: {rel[:80]}"
    flags = sweep.git(["ls-files", "-v"], path, owner)
    if any(line[:1].islower() or line[:1] == "S" for line in flags.splitlines()):
        return "a flag hides changes (assume-unchanged or skip-worktree)"
    return None


def stash_problem(repo, owner, branch, head):
    out = sweep.git(["stash", "list", "--format=%P%x09%gs"], repo, owner)
    short = branch.removeprefix("refs/heads/") if branch else None
    for line in out.splitlines():
        parents, _, subject = line.partition("\t")
        if head and head in parents.split():
            return "a stash was made on its HEAD"
        if short and re.search(r"\bon " + re.escape(short) + ":", subject, re.I):  # "WIP on b:" and "On b: msg"
            return "a stash was made on its branch"
        if not short and "(no branch)" in subject:
            return "a stash was made on a detached HEAD"
    return None


def remotes(repo, owner):
    try:
        out = sweep.git(["config", "--get-regexp", r"^remote\..*\.url$"], repo, owner)
    except RuntimeError:
        return []
    urls = [line.split(" ", 1)[1] for line in out.splitlines() if " " in line]
    return sorted({unpushed.CREDENTIALS.sub(r"\1", u) for u in urls})


def size_kb(path):
    return sweep.size_bytes(path) // 1024


def cheap_checks(path, repo, row, texts, idle_days, now):
    """Folder, owner, mounts, age, lock and live processes. Returns (why kept or None, gitdir, owner).

    texts is the process list, or a function that reads it: then it is read last, after the walk.
    """
    try:
        owner = owner_of(path)
        if owner[0] != owner_of(repo)[0]:
            return "owned by another account than the repo", None, None
        sweep.run_as(owner)
    except OSError as exc:
        return f"owner check: {exc}", None, None
    gitdir, why = admin_dir(path, repo, owner)
    if why:
        return why, None, None
    st = os.lstat(path)
    row["dir_id"] = [st.st_dev, st.st_ino]
    row["gitdir"] = gitdir
    try:
        if any(m == path or m.startswith(path + os.sep) for m in sweep.mount_points()):
            return "a mount point is inside it", None, None
        newest, problem = newest_change(path, gitdir)
    except OSError as exc:
        return f"unreadable: {exc}", None, None
    if problem:
        return problem, None, None
    row["idle_days"] = round((now - newest) / 86400, 1)
    if now - newest < idle_days * 86400:
        return f"changed {row['idle_days']} days ago", None, None
    lock, reason = lock_state(gitdir, now)
    row["lock"] = reason
    if lock and lock != "expired":
        return lock, None, None
    for name in IN_PROGRESS:
        if os.path.lexists(os.path.join(gitdir, name)):
            return f"in progress: {name}", None, None
    if sweep.referenced(texts() if callable(texts) else texts, path, None):
        return "live process reference", None, None
    return None, gitdir, owner


def judge(repo, path, texts, verified, idle_days, now, recheck=None):
    """Return the plan row for one worktree. action is "remove" or "keep"."""
    row = {"path": path, "repo": repo, "owner": "", "branch": None, "head": None, "remotes": [], "lock": ""}
    try:
        import pwd
        row["owner"] = pwd.getpwuid(os.lstat(path).st_uid).pw_name
    except (KeyError, OSError):
        pass

    def keep(reason):
        row.update(action="keep", reason=reason)
        return row

    why, gitdir, owner = cheap_checks(path, repo, row, texts, idle_days, now)
    if why:
        return keep(why)
    try:
        listed = list_worktrees(repo, owner)
        if path not in listed:
            return keep("not a registered linked worktree")
        row["branch"] = listed[path]["branch"]
        row["head"] = sweep.git(["rev-parse", "--verify", "-q", "HEAD"], path, owner)
        if os.path.lexists(os.path.join(path, ".gitmodules")) or os.path.lexists(os.path.join(row["gitdir"], "modules")):
            # git worktree remove refuses them, and a submodule's own config could name a filter
            return keep("has submodules")
        config = sweep.git(["config", "--list", "--name-only", "-z"], path, owner).split("\0")
        if any(sweep.RISKY_CONFIG.match(key) for key in config):  # git status would run it, even in a dry run
            return keep("its config runs a program on files (a filter or an include)")
        if any(key.lower() == "core.worktree" for key in config):  # git status would look at another folder
            return keep("its config points core.worktree elsewhere")
        why = status_problem(path, owner)
        if why:
            return keep(why)
        why = stash_problem(repo, owner, row["branch"], row["head"])
        if why:
            return keep(why)
        if sweep.git(["rev-list", "-n1", "HEAD", "--not", "--remotes"], path, owner):
            if row["head"] not in verified:
                row["remotes"] = remotes(repo, owner)
                return keep("HEAD has commits on no remote")
            row["verified"] = True
        row["kb"] = size_kb(path)
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as exc:
        return keep(f"check failed: {exc}")
    if recheck is not None:
        again = {}
        why, _, _ = cheap_checks(path, repo, again, recheck, idle_days, clock())
        if why:
            return keep(f"{why} (changed during the check)")
        if again["dir_id"] != row["dir_id"]:
            return keep("the folder was replaced during the check")
        try:
            if sweep.git(["rev-parse", "--verify", "-q", "HEAD"], path, owner) != row["head"]:
                return keep("HEAD moved during the check")
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            return keep(f"check failed: {exc}")
        row["lock"] = again.get("lock", "")
    row.update(action="remove", reason="idle, clean, pushed")
    return row


clock = time.time  # main() fixes it to --now in tests


def remove_worktree(row, owner):
    """Unlock an expired lock, run `git worktree remove` (no --force), lock again on failure. Return error or None."""
    path, repo, reason = row["path"], row["repo"], row.get("lock")
    lockfile = os.path.join(row["gitdir"], "locked")
    try:
        if reason:
            try:
                with open(lockfile, encoding="utf-8", errors="replace") as fh:
                    if fh.read().strip() != reason:
                        return "kept: the lock changed since the check"
            except FileNotFoundError:
                return "kept: the lock changed since the check"
            sweep.git(["worktree", "unlock", path], repo, owner)
        sweep.git(["worktree", "remove", path], repo, owner)
    except (RuntimeError, OSError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        note = ""
        # Decide from the state on disk, not from what returned: a signal can land after git unlocked.
        if reason and os.path.isdir(path) and not os.path.lexists(lockfile):
            try:
                sweep.git(["worktree", "lock", "--reason", reason, path], repo, owner)
                note = "; its expired lock was put back"
            except (RuntimeError, OSError, subprocess.SubprocessError, KeyboardInterrupt) as relock:
                note = f"; it is UNLOCKED, the lock could not be put back: {relock!r}"
        if isinstance(exc, KeyboardInterrupt):
            raise KeyboardInterrupt(f"{exc}{note}") from exc
        return f"{exc}{note}"
    if os.path.lexists(path):
        return "git reported success but the folder is still there"
    return None


# ---------------------------------------------------------------- plan and run

def build_plan(pairs, odd, verified, idle_days, now):
    texts = sweep.live_references()
    rows = [judge(repo, path, texts, verified, idle_days, now) for repo, path in pairs]
    for repo, path, reason in odd:
        rows.append({"path": path, "repo": repo, "action": "keep", "reason": reason})
    return rows


def write_manifest(log_dir, rows):
    os.makedirs(log_dir, mode=0o750, exist_ok=True)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    manifest = os.path.join(log_dir, f"{stamp}-worktrees.jsonl")
    fd = os.open(manifest, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o640)
    try:
        with os.fdopen(fd, "w") as fh:
            for row in rows:
                fh.write(json.dumps({"plan": row}) + "\n")
            for row in rows:
                if row["action"] == "keep":
                    fh.write(json.dumps({"path": row["path"], "result": f"kept: {row['reason']}"}) + "\n")
    except OSError:
        try:
            os.unlink(manifest)
        except OSError:
            pass
        raise
    return manifest


def run_removals(rows, verified, idle_days, record):
    """Remove the planned worktrees, judging each one again first. Return (removed, kept, failed, kb)."""
    done = skipped = failed = freed = 0
    todo = [r for r in rows if r["action"] == "remove"]
    for index, row in enumerate(todo):
        path = row["path"]
        if not record.ok:
            failed += 1
            say(f"STOPPED before {path}: the manifest cannot record results. Later worktrees were not touched.")
            break
        try:
            again = judge(row["repo"], path, sweep.live_references(), verified, idle_days, clock(),
                          recheck=sweep.live_references)
            if again["action"] != "remove":
                skipped += 1
                record({"path": path, "result": f"kept: {again['reason']} at removal time"})
                continue
            if again["dir_id"] != row["dir_id"] or again["head"] != row["head"]:
                skipped += 1
                record({"path": path, "result": "kept: not the worktree planned, at removal time"})
                continue
            error = remove_worktree(again, owner_of(path))
            if error and error.startswith("kept: "):
                skipped += 1
                record({"path": path, "result": error})
                continue
            if error:
                failed += 1
                say(f"FAILED {path}: {error}")
                record({"path": path, "result": f"FAILED: {error}"})
                continue
            done += 1
            freed += again["kb"]
            record({"path": path, "kb": again["kb"], "branch": again["branch"], "head": again["head"],
                    "result": "removed"})
        except (OSError, RuntimeError) as exc:
            failed += 1
            say(f"FAILED {path}: {exc}")
            record({"path": path, "result": f"FAILED: {exc}"})
        except (Abort, subprocess.SubprocessError, KeyboardInterrupt) as exc:
            failed += 1
            say(f"INTERRUPTED at {path}: {exc!r}. Later worktrees were not touched.")
            record({"path": path, "result": f"FAILED: interrupted {exc!r}"})
            for rest in todo[index + 1:]:
                skipped += 1
                record({"path": rest["path"], "result": "kept: the run stopped before this worktree"})
            break
    return done, skipped, failed, freed


# ---------------------------------------------------------------- GitHub step (normal user)

def gh(args):
    result = subprocess.run(["gh"] + args, capture_output=True, text=True, timeout=GH_TIMEOUT)
    return result.returncode, result.stdout, result.stderr


def github_verdict(row):
    branch = (row.get("branch") or "").removeprefix("refs/heads/")
    if not branch:
        return "KEEP detached HEAD, no branch to look up"
    slugs = sorted({s for s in (unpushed.slug(u) for u in row.get("remotes") or []) if s})
    if not slugs:
        return "KEEP no github remote"
    notes = []
    for repo_slug in slugs:
        code, out, err = gh(["pr", "list", "-R", repo_slug, "--head", branch, "--state", "merged",
                             "--json", "number,headRefOid"])
        if code != 0:
            notes.append(f"{repo_slug}: gh error {err.strip()[:80]}")
            continue
        try:
            prs = json.loads(out or "[]")
            match = [p["number"] for p in prs if p.get("headRefOid") == row["head"]]
            other = [p["number"] for p in prs if p.get("headRefOid") != row["head"]]
        except (ValueError, TypeError, KeyError, AttributeError):
            notes.append(f"{repo_slug}: gh answer not understood")
            continue
        if match:
            return f"SAFE merged PR {repo_slug}#{match[0]} has head {row['head'][:12]}"
        if other:
            notes.append(f"{repo_slug}: merged PR #{other[0]} has another head")
    return "KEEP " + ("; ".join(notes) if notes else "no merged PR from this branch")


def github_check(plan_path, heads_out):
    code, _, err = gh(["auth", "status"])
    if code != 0:
        say(f"ABORT: gh is not usable: {err.strip()[:120]}. Nothing written.")
        return 1
    with open(plan_path, encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh if line.strip()]
    todo = [r for r in rows if r.get("reason") == "HEAD has commits on no remote" and r.get("head")]
    safe = set()
    for row in todo:
        verdict = github_verdict(row)
        say(f"{verdict.split(' ')[0]:4} {row['path']} [{(row.get('branch') or '').removeprefix('refs/heads/')}]"
            f" {verdict.split(' ', 1)[1]}")
        if verdict.startswith("SAFE") and sweep.SHA.match(row["head"]):
            safe.add(row["head"])
    try:
        with open(heads_out, "w", encoding="utf-8") as fh:
            fh.write("".join(h + "\n" for h in sorted(safe)))
    except OSError as exc:
        say(f"ABORT: cannot write {heads_out}: {exc}")
        return 1
    say(f"unpushed worktrees: {len(todo)}; {len(safe)} SAFE heads written to {heads_out}")
    return 0


# ---------------------------------------------------------------- main

def interrupted(signum, frame):
    raise KeyboardInterrupt(f"signal {signum}")


def parse_args():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--execute", action="store_true", help="remove; without it this is a dry run")
    p.add_argument("--list", action="store_true", help="dry run: print every plan row to stdout as JSON lines, and the report to stderr")
    p.add_argument("--max-items", type=int, help="--execute aborts above this many planned worktrees (required with --execute)")
    p.add_argument("--max-gb", type=float, help="--execute aborts above this planned du size (required with --execute)")
    p.add_argument("--verified-heads", metavar="FILE", help="commit ids (one per line) that --github-check found as the head of a merged PR")
    p.add_argument("--github-check", metavar="PLAN", help="normal user: ask GitHub about the unpushed worktrees in a --list plan")
    p.add_argument("--heads-out", metavar="FILE", help="with --github-check: write the SAFE heads here")
    p.add_argument("--projects-glob", default=DEFAULT_PROJECTS_GLOB, help="where the projects folders are; anything but the default is for tests")
    p.add_argument("--log-dir", default=DEFAULT_LOG_DIR, help="folder for the manifests")
    p.add_argument("--now", type=float, help=argparse.SUPPRESS)  # tests only, with a non-default --projects-glob
    return p.parse_args()


def usage_problem(args):
    if args.github_check:
        if args.execute or args.list or args.verified_heads:
            return "--github-check runs on its own"
        if not args.heads_out:
            return "--github-check needs --heads-out"
        if os.geteuid() == 0:
            return "--github-check asks GitHub: run it as a normal user, never as root"
        return None
    if args.heads_out:
        return "--heads-out belongs with --github-check"
    if args.execute and args.list:
        return "--list is for a dry run; do not pass it with --execute"
    if args.execute and (args.max_items is None or args.max_gb is None):
        return "--execute needs --max-items and --max-gb, the limits the owner approved"
    if (args.max_items is None) != (args.max_gb is None):
        return "give --max-items and --max-gb together"
    if args.now is not None and args.projects_glob == DEFAULT_PROJECTS_GLOB:
        return "--now is for tests only"
    if args.projects_glob == DEFAULT_PROJECTS_GLOB and os.geteuid() != 0:
        return "run as root, or it cannot read every account or see every process"
    if not os.path.isdir("/proc/self"):
        return "needs /proc (Linux)"
    return None


def main():
    global clock
    args = parse_args()
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.stderr.reconfigure(errors="backslashreplace")
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    problem = usage_problem(args)
    if problem:
        say(f"USAGE: {problem}")
        return 2
    if args.github_check:
        try:
            return github_check(args.github_check, args.heads_out)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
            say(f"ABORT: {exc!r}")
            return 1
    verified = set()
    if args.verified_heads:
        try:
            verified = set(sweep.read_lines(args.verified_heads, "verified-heads"))
        except ValueError as exc:
            say(f"USAGE: {exc}")
            return 2
        bad = [line for line in verified if not sweep.SHA.match(line)]
        if bad:
            say(f"USAGE: --verified-heads has a line that is not a commit id: {bad[0][:60]}")
            return 2
    if args.now is not None:
        clock = lambda: args.now  # noqa: E731
    now = clock()
    report = sys.stderr if args.list else sys.stdout
    try:
        pairs, odd = candidates(find_repos(args.projects_glob))
        rows = build_plan(pairs, odd, verified, IDLE_DAYS, now)
    except (Abort, OSError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        say(f"ABORT: {exc!r}. Nothing removed.", report)
        return 1
    plan = [r for r in rows if r["action"] == "remove"]
    kept = [r for r in rows if r["action"] == "keep"]
    total_kb = sum(r.get("kb", 0) for r in plan)
    over = args.max_items is not None and (len(plan) > args.max_items or total_kb > args.max_gb * 1048576)
    reasons = {}
    for r in kept:
        key = re.split(r"[:(]| \d", r["reason"], maxsplit=1)[0].strip()
        reasons[key] = reasons.get(key, 0) + 1
    say(f"worktrees looked at: {len(rows)}; kept {len(kept)}", report)
    for key, count in sorted(reasons.items(), key=lambda kv: -kv[1]):
        say(f"  {count:5}  {key}", report)
    say(f"plan total: {len(plan)} worktrees, {total_kb / 1048576:.1f} GB by du"
        + (f" (limits: {args.max_items} worktrees, {args.max_gb:g} GB)" if args.max_items is not None else ""), report)
    say("largest:", report)
    for r in sorted(plan, key=lambda r: -r["kb"])[:15]:
        say(f"  {r['kb'] / 1024:8.0f} MB  {r['path']}", report)
    if args.list:
        try:
            for r in rows:
                sys.stdout.write(json.dumps(r) + "\n")
            sys.stdout.flush()
        except OSError as exc:
            say(f"ABORT: cannot write the list: {exc}. Nothing removed.", report)
            return 1
    if not args.execute:
        if over:
            say("over a limit: --execute with these limits would abort", report)
        say("dry run: nothing removed", report)
        return 0
    if over:
        say("ABORT: the plan is over a limit. Nothing removed. Ask the owner before you raise it.")
        return 1
    try:
        manifest = write_manifest(args.log_dir, rows)
        record = sweep.Recorder(open(manifest, "a", buffering=1))
    except OSError as exc:
        say(f"ABORT: cannot write the manifest: {exc}. Nothing removed.")
        return 1
    say(f"manifest: {manifest}")
    done, skipped, failed, freed = run_removals(rows, verified, IDLE_DAYS, record)
    try:
        record({"summary": {"removed": done, "kept": len(kept) + skipped, "failed": failed,
                            "gb_du": round(freed / 1048576, 1)}})
        say(f"removed {done} ({freed / 1048576:.1f} GB by du; the net saving can be much lower), "
            f"kept {skipped} that changed since planning, failed {failed}")
    except KeyboardInterrupt:
        return 3
    return 3 if failed or not record.ok else 0


if __name__ == "__main__":
    code = main()
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except OSError:
        pass
    os._exit(code)
