#!/usr/bin/env python3
"""List the unpushed branch heads that keep finished job folders, then check them against GitHub.

Two steps, run as two different users. Neither deletes anything.

1. As root, read-only, no network. Input is the plan that `jobs_sweep.py --list` printed:
       sudo -n python3 -I /path/to/jobs_unpushed.py --plan plan.jsonl > kept.jsonl
   Output is one JSON line per kept clone (and per unpushed ref in it): job, owner, name, repo,
   remote_url, problem, and for a ref: branch, head, ahead, last. Git runs the way jobs_sweep.py
   runs it: as the clone's owner, in a clean environment, writing nothing.

2. As a normal user with `gh` signed in. It refuses to run as root:
       python3 -I /path/to/jobs_unpushed.py --check kept.jsonl \\
           --heads-out verified-heads.txt --safe-jobs-out safe-jobs.txt
   For each head it asks GitHub for the pull requests that contain the commit
   (repos/<owner>/<repo>/commits/<sha>/pulls):
       a merged pull request         SAFE
       any other answer              KEEP
       the commit is unknown to GitHub but a branch of the same name has a merged pull request
                                     REVIEW (a person decides; never written to the heads file)
   It writes the SAFE commit ids to --heads-out (for `jobs_sweep.py --verified-heads`), the job
   folders where every clone is SAFE to --safe-jobs-out (for `jobs_sweep.py --only`), and prints a
   per-job report. `jobs_sweep.py` still checks every rule again before it deletes. Only the remote
   named in the clone's config as a github.com URL is asked; any other host is KEEP.

This file loads jobs_sweep.py from its own folder, so keep the two together.

Exit codes:
    0  finished
    1  --check cannot use `gh` (not installed, or not signed in), or a file cannot be read or written
    2  usage error
"""
import argparse
import importlib.util
import json
import os
import re
import subprocess
import sys


def load_sweep():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "jobs_sweep.py")
    spec = importlib.util.spec_from_file_location("jobs_sweep", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


sweep = load_sweep()

GH_TIMEOUT = 60
GITHUB = re.compile(r"^(?:https?://(?:[^/@]+@)?|ssh://(?:[^/@]+@)?|git@)github\.com[:/]([^/\s]+)/([^/\s]+?)(?:\.git)?/?$")
CREDENTIALS = re.compile(r"^([a-z+]+://)[^/@]+@")
UNKNOWN_COMMIT = ("HTTP 422", "No commit found", "Not a valid commit")


def say(message, stream=None):
    try:
        print(message, file=stream or sys.stdout, flush=True)
    except (OSError, ValueError):
        pass


def remote_url(repo, owner):
    """Return the clone's github.com URL if it has one, else its first URL, else "". Credentials are removed."""
    try:
        out = sweep.git(["config", "--local", "--get-regexp", r"^remote\..*\.url$"], repo, owner)
    except (RuntimeError, OSError):
        return ""
    urls = [line.split(" ", 1)[1] for line in out.splitlines() if " " in line]
    urls.sort(key=lambda u: not GITHUB.match(u))
    return CREDENTIALS.sub(r"\1", urls[0]) if urls else ""


def head_rows(repo, base, owner):
    """Return one row per unpushed ref of a clone."""
    rows = []
    for name, commit in sweep.unpushed_tips(repo, owner):
        ahead = sweep.git(["rev-list", "--count", commit, "--not", "--remotes"], repo, owner)
        last = sweep.git(["log", "-1", "--format=%cI %s", commit], repo, owner)
        rows.append(dict(base, branch=name.removeprefix("refs/heads/"), head=commit, ahead=int(ahead), last=last[:120]))
    return rows


def list_kept(plan_path):
    """Yield the rows of step 1."""
    with open(plan_path, encoding="utf-8") as fh:
        plan = [json.loads(line) for line in fh if line.strip()]
    for job in plan:
        if job.get("action") != "keep" or job.get("reason") != "repo check":
            continue
        for entry in job.get("repos", []):
            repo = entry["repo"]
            base = {"job": job["job"], "owner": job.get("owner", ""), "name": job.get("name", ""),
                    "repo": repo, "problem": entry["problem"]}
            try:
                # The account is the owner of the job's tmp/ (as in jobs_sweep.py), and the clone must be inside it.
                tmp = os.path.join(job["job"], "tmp")
                if os.path.islink(job["job"]) or os.path.islink(tmp):
                    raise OSError("the job folder or tmp is a symlink")
                st = os.lstat(tmp)
                if not (os.path.realpath(repo) + os.sep).startswith(os.path.realpath(tmp) + os.sep):
                    raise OSError("the clone is not inside the job's tmp")
                owner = (st.st_uid, st.st_gid)
                sweep.run_as(owner)
                base["remote_url"] = remote_url(repo, owner)
                found = head_rows(repo, base, owner) if entry["problem"] == "unpushed heads" else [base]
            except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
                found = [dict(base, problem=f"check failed: {exc}", remote_url=base.get("remote_url", ""))]
            yield from (found or [dict(base, problem="unpushed heads gone since the plan")])


# ---------------------------------------------------------------- step 2

def gh(args):
    result = subprocess.run(["gh"] + args, capture_output=True, text=True, timeout=GH_TIMEOUT)
    return result.returncode, result.stdout, result.stderr


def slug(url):
    match = GITHUB.match(url or "")
    return f"{match.group(1)}/{match.group(2)}" if match else None


def verdict_for(repo_slug, row):
    """Return the verdict text for one unpushed head."""
    code, out, err = gh(["api", f"repos/{repo_slug}/commits/{row['head']}/pulls"])
    if code == 0:
        try:
            prs = json.loads(out or "[]")
            merged = [p["number"] for p in prs if p.get("merged_at")]
            open_or_closed = [f"#{p['number']}:{p.get('state', '?')}" for p in prs if not p.get("merged_at")]
        except (ValueError, TypeError, KeyError, AttributeError):
            return "KEEP gh answer not understood"
        if merged:
            return "SAFE merged PR " + ",".join(f"#{n}" for n in merged)
        if open_or_closed:
            return "KEEP PR not merged " + ",".join(open_or_closed)
        return "KEEP no pull request has this commit"
    if not any(text in err for text in UNKNOWN_COMMIT):
        if "HTTP 404" in err:
            return "KEEP repo not found or no access"
        return f"KEEP gh error: {err.strip()[:100]}"
    branch = row.get("branch", "")
    if branch and branch != "HEAD":
        code, out, _ = gh(["pr", "list", "-R", repo_slug, "--head", branch, "--state", "merged", "--json", "number"])
        try:
            numbers = [p["number"] for p in json.loads(out or "[]")] if code == 0 else []
        except (ValueError, TypeError, KeyError):
            numbers = []
        if numbers:
            return "REVIEW head not on GitHub; branch name has merged PR " + ",".join(f"#{n}" for n in numbers)
    return "KEEP head not on GitHub"


def check(kept_path, heads_out, jobs_out):
    code, _, err = gh(["auth", "status"])
    if code != 0:
        say(f"ABORT: gh is not usable: {err.strip()[:120]}. Nothing written.")
        return 1
    with open(kept_path, encoding="utf-8") as fh:
        rows = [json.loads(line) for line in fh if line.strip()]
    cache = {}
    for row in rows:
        if "head" not in row:
            row["verdict"] = "KEEP " + row["problem"]
        elif not slug(row.get("remote_url")):
            row["verdict"] = "KEEP no github remote"
        else:
            key = (slug(row["remote_url"]), row["head"], row.get("branch", ""))
            if key not in cache:
                cache[key] = verdict_for(key[0], row)
            row["verdict"] = cache[key]
    jobs = {}
    for row in rows:
        jobs.setdefault(row["job"], []).append(row)
    safe_heads = sorted({r["head"] for r in rows if r["verdict"].startswith("SAFE")})
    safe_jobs, review = [], 0
    for job, job_rows in jobs.items():
        words = {r["verdict"].split(" ")[0] for r in job_rows}
        if words == {"SAFE"}:
            safe_jobs.append(job)
            continue
        label = "REVIEW" if words <= {"SAFE", "REVIEW"} else "KEEP"
        review += label == "REVIEW"
        say(f"\n{label} {job} [{job_rows[0].get('name', '')}]")
        for r in job_rows:
            if not r["verdict"].startswith("SAFE"):
                say(f"   {r['verdict']} | {r['repo'].split('/tmp/', 1)[-1]} | {r.get('branch', '')} "
                    f"| ahead {r.get('ahead', '')} | {r.get('last', '')[:90]}")
    try:
        with open(heads_out, "w", encoding="utf-8") as fh:
            fh.write("".join(h + "\n" for h in safe_heads))
        with open(jobs_out, "w", encoding="utf-8") as fh:
            fh.write("".join(j + "\n" for j in sorted(safe_jobs)))
    except OSError as exc:
        say(f"ABORT: cannot write the output files: {exc}")
        return 1
    say(f"\njobs: {len(safe_jobs)} SAFE, {review} REVIEW, {len(jobs) - len(safe_jobs) - review} KEEP; "
        f"{len(safe_heads)} verified heads written to {heads_out}; SAFE jobs written to {jobs_out}")
    return 0


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--plan", metavar="FILE", help="step 1 (root): the plan from `jobs_sweep.py --list`")
    p.add_argument("--check", metavar="FILE", help="step 2 (normal user): the step 1 output")
    p.add_argument("--heads-out", metavar="FILE", help="with --check: write the SAFE commit ids here")
    p.add_argument("--safe-jobs-out", metavar="FILE", help="with --check: write the SAFE job folders here")
    args = p.parse_args()
    problem = None
    if bool(args.plan) == bool(args.check):
        problem = "give exactly one of --plan and --check"
    elif args.check and not (args.heads_out and args.safe_jobs_out):
        problem = "--check needs --heads-out and --safe-jobs-out"
    elif args.check and os.geteuid() == 0:
        problem = "--check asks GitHub: run it as a normal user, never as root"
    elif args.plan and (args.heads_out or args.safe_jobs_out):
        problem = "--heads-out and --safe-jobs-out belong with --check"
    if problem:
        say(f"USAGE: {problem}")
        return 2
    try:
        if args.plan:
            for row in list_kept(args.plan):
                say(json.dumps(row))
            return 0
        return check(args.check, args.heads_out, args.safe_jobs_out)
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        say(f"ABORT: {exc!r}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
