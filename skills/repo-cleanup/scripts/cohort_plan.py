#!/usr/bin/env python3
"""cohort_plan.py - build the per-repo plan TSVs that `stale-archive.sh --plan` takes.

One "cohort" of stale branches across many child repos; every gate is rechecked right
before the run. Read-only except for the plan files written into --out-dir (and the
`git fetch --prune origin` per repo, unless --no-fetch).

Usage:
  python3 cohort_plan.py --root DIR --cohort cohort.tsv --gate landed|superseded --out-dir DIR \
      [--in-use in-use.tsv]... [--min-age-days N] [--no-fetch] [--now 2026-11-26T00:00:00Z]

  cohort.tsv   repo<TAB>branch[<TAB>pr-number]  (blank lines and # comments ignored;
               pr is required on every row for --gate superseded)
  --in-use     repo<TAB>branch rows (an optional "REPO<TAB>BRANCH" header is skipped);
               repo "*" matches every repo. Branches in use on other machines.
  repo dir     <root>/<repo>; a repo equal to basename(--root) means --root itself.

  --out-dir    must be absent or empty (usage error otherwise), so no older plan can linger.
  --no-fetch   offline mode: trusts the local refs/remotes/origin/* refs, including the local
               origin/HEAD symref for the default branch. Without it the default branch is read
               from the server (`git ls-remote --symref origin HEAD`) after the fetch.
  --min-age-days  a branch is fresh when its last activity (tip commit time, or the PR updatedAt
               when a pr number is given) is younger than this; default 30.

Output (stdout): `STATUS<TAB>repo<TAB>branch<TAB>detail` per row (OK|SKIP|GONE|ERROR), then
`PLAN<TAB>repo<TAB>path<TAB>n rows` per repo, then `SUMMARY ok=N skip=N gone=N error=N`.
Diagnostics go to stderr. Exit 0 = no ERROR row, 1 = any ERROR row, 2 = usage error (no
plan file written). Fails closed: any unexpected exception for a row is ERROR, never OK.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
ADDED_LINES = os.path.join(HERE, "added-lines-check.sh")
PROTECTED_NAMES = {"staging", "develop", "production", "HEAD", "main", "master"}
PROTECTED_PREFIXES = ("backup/", "sync-backup/", "release/")


class Usage(Exception):
    pass


def eprint(*a):
    print(*a, file=sys.stderr)


def run(args):
    """Run an argument list; returns (rc, stdout, stderr). Never raises on non-zero exit."""
    p = subprocess.run(args, capture_output=True, text=True)
    return p.returncode, p.stdout, p.stderr


def parse_time(s):
    """ISO-8601 UTC (with Z or offset) -> aware datetime."""
    s = s.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    d = datetime.fromisoformat(s)
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d


def read_cohort(path, gate):
    rows = []
    seen = set()
    try:
        lines = open(path, encoding="utf-8").read().splitlines()
    except OSError as e:
        raise Usage(f"cannot read cohort file: {e}")
    for n, line in enumerate(lines, 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        f = line.split("\t")
        if len(f) < 2 or len(f) > 3:
            raise Usage(f"{path}:{n}: expected repo<TAB>branch[<TAB>pr]")
        f = [x.strip() for x in f]
        if any(x == "" for x in f):
            raise Usage(f"{path}:{n}: empty field")
        repo, branch = f[0], f[1]
        pr = f[2] if len(f) == 3 else None
        if pr is not None and not pr.isdigit():
            raise Usage(f"{path}:{n}: pr must be numeric, got {pr!r}")
        if gate == "superseded" and pr is None:
            raise Usage(f"{path}:{n}: pr column required for --gate superseded")
        if "/" in repo or repo in (".", ".."):
            raise Usage(f"{path}:{n}: bad repo name {repo!r}")
        if (repo, branch) in seen:
            raise Usage(f"{path}:{n}: duplicate row {repo}/{branch}")
        seen.add((repo, branch))
        rows.append((repo, branch, pr))
    return rows


def read_in_use(paths):
    used = set()
    for path in paths:
        try:
            lines = open(path, encoding="utf-8").read().splitlines()
        except OSError as e:
            raise Usage(f"cannot read in-use file: {e}")
        for n, line in enumerate(lines, 1):
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            f = [x.strip() for x in line.split("\t")]
            if f[0] == "REPO" and len(f) > 1 and f[1] == "BRANCH":
                continue
            if len(f) < 2 or not f[0] or not f[1]:
                raise Usage(f"{path}:{n}: expected repo<TAB>branch")
            used.add((f[0], f[1]))
    return used


def repo_dir(root, repo):
    d = root if repo == os.path.basename(root) else os.path.join(root, repo)
    if not os.path.isdir(d):
        raise Usage(f"repo dir missing: {d}")
    rc, out, _ = run(["git", "-C", d, "rev-parse", "--is-inside-work-tree"])
    if rc != 0 or out.strip() != "true":
        raise Usage(f"not a git work tree: {d}")
    # A plain subfolder of a repo passes the check above; require the repo root itself.
    rc, out, _ = run(["git", "-C", d, "rev-parse", "--show-toplevel"])
    if rc != 0 or os.path.realpath(out.strip()) != os.path.realpath(d):
        raise Usage(f"not a repo root: {d}")
    return d


def one_line(s, limit=200):
    """A detail fit for one TSV field: credentials in URLs masked, whitespace folded, bounded."""
    s = re.sub(r"(://)[^/@\s]+@", r"\1***@", str(s))
    return " ".join(s.split())[:limit]


def github_slug(url):
    m = re.fullmatch(r"(?:(?:ssh://)?git@github\.com[:/]|https://(?:[^@/\s]+@)?github\.com/)([^/\s]+)/([^/\s]+?)(?:\.git)?/?",
                     url.strip())
    if not m:
        raise ValueError("origin is not a github.com URL")  # never echo the URL: it can hold a token
    return f"{m.group(1)}/{m.group(2)}"


def is_protected(branch, default):
    return branch == default or branch in PROTECTED_NAMES or branch.startswith(PROTECTED_PREFIXES)


def worktree_branches(d):
    rc, out, err = run(["git", "-C", d, "worktree", "list", "--porcelain"])
    if rc != 0:
        raise RuntimeError(f"git worktree list failed: {err.strip()}")
    names = {l[len("branch refs/heads/"):] for l in out.splitlines() if l.startswith("branch refs/heads/")}
    # A checked-out branch can track an origin branch of another name: that origin branch is in use too.
    rc, out, err = run(["git", "-C", d, "for-each-ref", "--format=%(refname)%09%(upstream)", "refs/heads"])
    if rc != 0:
        raise RuntimeError(f"git for-each-ref failed: {err.strip()}")
    used = set(names)
    for line in out.splitlines():
        ref, _, up = line.partition("\t")
        if ref[len("refs/heads/"):] in names and up.startswith("refs/remotes/origin/"):
            used.add(up[len("refs/remotes/origin/"):])
    return used


def added_lines(d, default, tip):
    """-> (rc, last stdout line, first stderr line). Checks the resolved tip SHA against the fully
    qualified remote base, so a local tag or branch named origin/<x> cannot stand in for either."""
    rc, out, err = run(["bash", ADDED_LINES, "--repo", d, "--base", f"refs/remotes/origin/{default}", tip])
    lines = [l for l in out.splitlines() if l.strip()]
    elines = [l for l in err.splitlines() if l.strip()]
    return rc, (lines[-1] if lines else ""), (elines[0] if elines else "")


def classify(rc, last):
    """Map added-lines-check's exit code + last line to landed|missing|unverified, else None.
    Anything without a real `verdict ...` line is None, which callers turn into ERROR."""
    if rc == 0 and last.endswith("verdict landed"):
        return "landed"
    if rc == 1 and "verdict MISSING" in last:
        return "missing"
    if rc == 1 and "verdict UNVERIFIED" in last:
        return "unverified"
    return None


def gh_pr(d, pr):
    rc, out, err = run(["git", "-C", d, "remote", "get-url", "origin"])
    if rc != 0:
        raise RuntimeError(f"no origin url: {err.strip()}")
    slug = github_slug(out)
    rc, out, err = run(["gh", "pr", "view", pr, "--repo", slug,
                        "--json", "headRefOid,baseRefName,state,updatedAt"])
    if rc != 0:
        raise RuntimeError(f"gh pr view failed: {err.strip()}")
    info = json.loads(out)
    info["_updated"] = parse_time(info["updatedAt"])
    return info


def server_default(d, no_fetch):
    """Default branch name. Raises RuntimeError when it cannot be established."""
    if no_fetch:
        rc, out, _ = run(["git", "-C", d, "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"])
        ref = out.strip()
        if rc != 0 or not ref.startswith("refs/remotes/origin/"):
            raise RuntimeError("cannot resolve origin default branch")
        name = ref[len("refs/remotes/origin/"):]
    else:
        rc, out, err = run(["git", "-C", d, "ls-remote", "--symref", "origin", "HEAD"])
        if rc != 0:
            raise RuntimeError(f"ls-remote failed: {err.strip()}")
        name = None
        for line in out.splitlines():
            m = re.fullmatch(r"ref: refs/heads/(\S+)\tHEAD", line.strip("\r"))
            if m:
                name = m.group(1)
                break
        if not name:
            raise RuntimeError("server reports no default branch")
    rc, _, _ = run(["git", "-C", d, "rev-parse", "-q", "--verify", f"refs/remotes/origin/{name}"])
    if rc != 0:
        raise RuntimeError(f"origin/{name} does not resolve locally")
    return name


def decide(d, repo, branch, pr, default, args, in_use, now):
    """-> (status, detail, sha or None). Raises on anything unexpected (caller maps to ERROR)."""
    rc, out, _ = run(["git", "-C", d, "rev-parse", "-q", "--verify", f"refs/remotes/origin/{branch}"])
    tip = out.strip()
    if rc != 0 or not tip:
        return "GONE", "no origin branch", None
    if is_protected(branch, default):
        return "SKIP", "protected", None
    if (repo, branch) in in_use or ("*", branch) in in_use:
        return "SKIP", "in use on another machine", None
    if branch in worktree_branches(d):
        return "SKIP", "checked out in a worktree here", None

    rc, out, err = run(["git", "-C", d, "log", "-1", "--format=%ct", tip])
    if rc != 0:
        return "ERROR", f"git log failed: {err.strip()}", None
    activity = datetime.fromtimestamp(int(out.strip()), tz=timezone.utc)

    pr_info = None
    if pr is not None:
        # PR activity counts toward the age in both gates; a gh failure is ERROR (raised).
        pr_info = gh_pr(d, pr)
        activity = max(activity, pr_info["_updated"])

    age = (now - activity).days
    if age < args.min_age_days:
        return "SKIP", f"fresh ({age}d)", None

    rc, last, err1 = added_lines(d, default, tip)
    v = classify(rc, last)
    extra = ""
    if args.gate == "landed":
        if v == "landed":
            pass
        elif v in ("missing", "unverified"):
            return "SKIP", f"not landed: {last}", None
        else:
            return "ERROR", f"added-lines-check rc={rc}: {err1 or last or 'no verdict'}", None
    else:
        state = pr_info.get("state")
        base = pr_info.get("baseRefName")
        match = pr_info.get("headRefOid") == tip
        if not (state == "MERGED" and base == default and match):
            return "SKIP", f"gate failed (state={state}, base={base}, head matches={'yes' if match else 'no'})", None
        if v == "unverified":
            return "SKIP", "unverified: no lines to trace", None
        if v not in ("landed", "missing"):
            return "ERROR", f"added-lines-check rc={rc}: {err1 or last or 'no verdict'}", None
        extra = f"; {last}"

    # The line check can take minutes: look again, so a checkout made meanwhile still skips.
    if branch in worktree_branches(d):
        return "SKIP", "checked out in a worktree here", None
    return "OK", f"{tip[:12]} age {age}d{extra}", tip


def write_plan(out_dir, repo, items):
    path = os.path.join(out_dir, f"{repo}.plan.tsv")
    fd, tmp = tempfile.mkstemp(dir=out_dir, prefix=f".{repo}.plan.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            for branch, sha in items:
                fh.write(f"{branch}\t{sha}\n")
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return path


def main(argv):
    ap = argparse.ArgumentParser(description="Build stale-archive plan TSVs for a cohort.")
    ap.add_argument("--root", required=True)
    ap.add_argument("--cohort", required=True)
    ap.add_argument("--gate", required=True, choices=["landed", "superseded"])
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--in-use", action="append", default=[])
    ap.add_argument("--min-age-days", type=int, default=30)
    ap.add_argument("--no-fetch", action="store_true")
    ap.add_argument("--now")
    try:
        args = ap.parse_args(argv)
    except SystemExit as e:
        return 2 if e.code not in (0, None) else 0

    # Validate everything before any write.
    try:
        root = os.path.abspath(args.root)
        rows = read_cohort(args.cohort, args.gate)
        in_use = read_in_use(args.in_use)
        now = parse_time(args.now) if args.now else datetime.now(timezone.utc)
        if args.min_age_days < 0:
            raise Usage("--min-age-days must be >= 0")
        dirs = {}
        for repo, _, _ in rows:
            if repo not in dirs:
                dirs[repo] = repo_dir(root, repo)
    except Usage as e:
        eprint(f"usage error: {e}")
        return 2
    except ValueError as e:
        eprint(f"usage error: {e}")
        return 2

    # --out-dir must start empty so no older plan can be mistaken for this run's.
    try:
        if os.path.exists(args.out_dir):
            if not os.path.isdir(args.out_dir) or os.listdir(args.out_dir):
                raise Usage(f"--out-dir must be absent or empty: {args.out_dir}")
        else:
            os.makedirs(args.out_dir)
    except Usage as e:
        eprint(f"usage error: {e}")
        return 2
    except OSError as e:
        eprint(f"usage error: cannot create --out-dir: {e}")
        return 2
    by_repo = {}
    for r in rows:
        by_repo.setdefault(r[0], []).append(r)

    counts = {"OK": 0, "SKIP": 0, "GONE": 0, "ERROR": 0}
    for repo, repo_rows in by_repo.items():
        d = dirs[repo]
        results = []  # (status, branch, detail, sha)
        default = None
        repo_err = None
        try:
            if not args.no_fetch:
                rc, _, err = run(["git", "-C", d, "fetch", "--prune", "--quiet", "origin"])
                if rc != 0:
                    repo_err = f"fetch failed: {err.strip()}"
            if repo_err is None:
                default = server_default(d, args.no_fetch)
        except Exception as e:  # fail closed
            repo_err = f"{type(e).__name__}: {e}"

        for _, branch, pr in repo_rows:
            if repo_err is not None:
                results.append(("ERROR", branch, repo_err, None))
                continue
            try:
                st, detail, sha = decide(d, repo, branch, pr, default, args, in_use, now)
            except Exception as e:  # fail closed
                st, detail, sha = "ERROR", f"{type(e).__name__}: {e}", None
            results.append((st, branch, detail, sha))

        ok_items = [(b, s) for st, b, _, s in results if st == "OK"]
        try:
            path = write_plan(args.out_dir, repo, ok_items)
        except Exception as e:
            eprint(f"cannot write plan for {repo}: {one_line(e)}")
            # No plan on disk: no row of this repo may read as OK, and the repo always
            # carries at least one ERROR so the exit code is 1 even with zero OK rows.
            results = [("ERROR", b, f"plan write failed: {e}", None) if st == "OK" else (st, b, dt, s)
                       for st, b, dt, s in results]
            results.append(("ERROR", "(plan)", f"plan write failed: {e}", None))
            ok_items, path = [], os.path.join(args.out_dir, f"{repo}.plan.tsv")
        for st, b, detail, _ in results:
            detail = one_line(detail)
            counts[st] += 1
            print(f"{st}\t{repo}\t{b}\t{detail}")
            if st == "ERROR":
                eprint(f"ERROR {repo} {b}: {detail}")
        print(f"PLAN\t{repo}\t{path}\t{len(ok_items)} rows")

    print(f"SUMMARY ok={counts['OK']} skip={counts['SKIP']} gone={counts['GONE']} error={counts['ERROR']}")
    return 1 if counts["ERROR"] else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
