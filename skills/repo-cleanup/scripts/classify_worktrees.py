#!/usr/bin/env python3
"""Classify every linked worktree of a workspace and its child repos. Read-only, apart from
`git fetch --prune origin` per repo (skip it with --no-fetch).

Usage:
  classify_worktrees.py --root DIR --out FILE.tsv --protect SWEEP.json [options]

  --root DIR             workspace root (the parent repo, or a folder of repos)
  --repos-file FILE      child repo list, one relative path per line (first field; # comments).
                         Default: DIR/scripts/child-repos.txt if present, else every immediate
                         subfolder of DIR that has a .git
  --protect FILE         live sessions: `sweep_sessions.py --json` output, a JSON list of paths,
                         or one absolute path per line. Required (fail closed).
  --no-protect-list      run with no session list (only when no other session can be open)
  --protect-path PATH    one more path to protect (repeatable). The cwd of this process is
                         always protected.
  --out FILE             the TSV to write (also prints a summary by verdict and by repo)
  --no-fetch             do not fetch; the remote state is then only as new as the last fetch
  --no-gh                do not look up pull requests
  --all-lines            run the added-lines check on every non-ancestor worktree, kept ones too
  --added-lines-check F  path of added-lines-check.sh (default: beside this script)
  --claude-dir DIR       default: CLAUDE_CONFIG_DIR or ~/.claude
  --fresh-days N         default 7        --live-minutes N   default 10

Verdict, first match wins: KEEP-SESSION, UNKNOWN (any check failed), KEEP-LIVE, KEEP-locked,
DIRTY-review, KEEP-fresh, MERGED-ancestor, MERGED-lines-landed, pushed-unmerged, LOCAL-ONLY-work.
A worktree whose folder is gone is MISSING-DIR.

Exit 0: table written, every row has a verdict. Exit 1: table written, but at least one row is
UNKNOWN or a listed repo was skipped (read stderr). Exit 2: usage or read error, no table.
"""
import argparse
import json
import os
import subprocess
import sys
import time
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import spring_lib as lib  # noqa: E402


def decide(f):
    """Pure verdict rule. f: errors, protected, live, locked, dirty, fresh, ancestor, lines, pushed."""
    if f["protected"]:
        return "KEEP-SESSION"
    if f["errors"] or f["lines"] == "ERROR":
        return "UNKNOWN"
    if f["live"]:
        return "KEEP-LIVE"
    if f["locked"]:
        return "KEEP-locked"
    if f["dirty"]:
        return "DIRTY-review"
    if f["fresh"]:
        return "KEEP-fresh"
    if f["ancestor"]:
        return "MERGED-ancestor"
    if f["lines"] == "landed":
        return "MERGED-lines-landed"
    if f["pushed"]:
        return "pushed-unmerged"
    return "LOCAL-ONLY-work"


def pr_tags(prs, head, default_name):
    """'#12:M:tip,#15:O:base=staging:old' from gh pr list JSON; 'none' when there is no PR."""
    if not prs:
        return "none"
    out = []
    for p in prs:
        tag = "#%s:%s" % (p["number"], str(p["state"])[:1])
        if p["baseRefName"] != default_name:
            tag += ":base=" + p["baseRefName"]
        tag += ":tip" if p["headRefOid"] == head else ":old"
        out.append(tag)
    return ",".join(out)


def gh_prs(slug, branch, head, default_name):
    try:
        p = subprocess.run(["gh", "pr", "list", "--repo", slug, "--head", branch, "--state", "all",
                            "--json", "number,state,baseRefName,headRefOid", "--limit", "5"],
                           capture_output=True, text=True, timeout=60)
        if p.returncode != 0:
            return "?"
        return pr_tags(json.loads(p.stdout), head, default_name)
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
        return "?"            # informational only: the verdict never reads this column


def github_slug(repo):
    rc, out = lib.git(repo, "remote", "get-url", "origin", ok=(0, 2))
    url = out.strip()
    for pre in ("git@github.com:", "https://github.com/", "ssh://git@github.com/"):
        if url.startswith(pre):
            slug = url[len(pre):]
            return slug[:-4] if slug.endswith(".git") else slug
    return ""


def upstream_state(wt, branch):
    """(label, pushed) where label is pushed, UNPUSHED:n, NO-UPSTREAM, GONE or DETACHED,
    with '(onOrigin)' added when HEAD is on origin under another ref."""
    pushed = False
    if not branch:
        label = "DETACHED"
    else:
        _, out = lib.git(wt, "for-each-ref", "--format=%(upstream)%09%(upstream:track)", "refs/heads/" + branch)
        up, _, track = out.strip().partition("\t")
        if not up:
            label = "NO-UPSTREAM"
        elif not up.startswith(lib.ORIGIN_PREFIX):
            # tracking a local branch, or a remote that is not origin, proves nothing
            label = "NO-UPSTREAM(%s)" % ("not-origin" if up.startswith("refs/remotes/") else "local-upstream")
        elif "gone" in track:
            label = "GONE"
        else:
            _, n = lib.git(wt, "rev-list", "--count", up + "..HEAD")
            n = int(n.strip())
            label = "pushed" if n == 0 else "UNPUSHED:%d" % n
            pushed = n == 0
    if not pushed and lib.remote_refs_containing(wt):
        label += "(onOrigin)"
        pushed = True
    return label, pushed


def _some(paths, limit=5):
    """The first few paths for the note column, so step 4 needs no hand-typed git."""
    more = len(paths) - limit
    return ", ".join(paths[:limit]) + (" (+%d more)" % more if more > 0 else "")


def classify_one(repo_rel, repo_dir, wt, default, slug, ctx, repo_error):
    path, branch = wt["path"], wt["branch"].replace("refs/heads/", "", 1)
    row = dict.fromkeys(lib.TSV_COLUMNS, "-")
    row.update(repo=repo_rel, repo_dir=repo_dir, path=path, branch=branch or "(detached)",
               locked="locked" if wt["locked"] else "-", default=default or "-", head=wt["head"] or "-")
    f = dict(errors=[], protected=lib.is_protected(path, ctx["protect"]), live=False, locked=wt["locked"],
             dirty=0, fresh=False, ancestor=False, lines="-", pushed=False)
    if "\t" in path or "\n" in path:
        f["errors"].append("path has a tab or a line break")
    if repo_error:
        f["errors"].append(repo_error)
    if not os.path.isdir(path):
        row.update(verdict="MISSING-DIR", note="folder is gone; `git worktree prune` clears the record")
        return row
    now = ctx["now"]
    try:
        age = lib.transcript_age(ctx["claude_dir"], path, now)
        pids = lib.processes_on(path, ctx["procs"]) if ctx["procs"] is not None else None
        if pids is None:
            f["errors"].append("process check did not run")
        f["live"] = bool(pids) or (age is not None and age < ctx["live_s"])
        # A worktree added minutes ago from an old commit (a review snapshot) is fresh too.
        f["fresh"] = (age is not None and age < ctx["fresh_s"]) or lib.created_age(path, now) < ctx["fresh_s"]
        row["live"] = "LIVE" if f["live"] else "no"

        head = lib.head_sha(path)
        row["head"] = head
        dirty = lib.dirty_entries(path)
        hidden = lib.hidden_files(path)
        f["dirty"] = len(dirty) + len(hidden)
        row["dirty"] = str(f["dirty"])
        notes = ["hidden:%d (skip-worktree or assume-unchanged): %s" % (len(hidden), _some(hidden))] if hidden else []
        if dirty:
            notes.append("dirty: " + _some([l[3:] for l in dirty]))
        seq = lib.sequencer_state(path)
        if seq:
            notes.append("sequencer:" + "+".join(seq))
            f["dirty"] = f["dirty"] or 1
        cage = lib.commit_age(path, "HEAD", now)
        row["age_days"] = str(int(cage // 86400))
        if cage < ctx["fresh_s"]:
            f["fresh"] = True
        row["fresh"] = "yes" if f["fresh"] else "no"
        ignored = lib.ignored_data(path)
        row["ignored"] = str(len(ignored))
        if ignored:
            notes.append("ignored data: " + _some(ignored))
        row["upstream"], f["pushed"] = upstream_state(path, branch)
        if default and not repo_error:
            _, n = lib.git(path, "rev-list", "--count", default + "..HEAD")
            row["ahead"] = n.strip()
            f["ancestor"] = lib.is_ancestor(path, "HEAD", default)
            row["ancestor"] = "yes" if f["ancestor"] else "no"
            needs_lines = not f["ancestor"] and (ctx["all_lines"] or decide(dict(f, lines="-")) in
                                                 ("pushed-unmerged", "LOCAL-ONLY-work"))
            if needs_lines:
                f["lines"] = lib.run_lines_check(ctx["lines_check"], path, default)
                row["lines"] = f["lines"]
                if f["lines"] == "ERROR":
                    f["errors"].append("added-lines check failed")
            if not f["ancestor"] and branch and slug and ctx["gh"]:
                row["pr"] = gh_prs(slug, branch, head, default.split("/", 1)[-1])
        if notes:
            row["note"] = "; ".join(notes)
    except (lib.GitError, lib.LivenessError, ValueError, OSError) as e:
        f["errors"].append(str(e))
    row["verdict"] = decide(f)
    if f["errors"]:
        row["note"] = lib.clean_field("ERROR: " + " | ".join(f["errors"]))[:300]
    return row


def child_repos(root, repos_file):
    """Relative repo paths to scan, '.' first. Returns (list, skipped notes)."""
    rels, skipped = ["."], []
    listing = repos_file or os.path.join(root, "scripts", "child-repos.txt")
    if repos_file or os.path.isfile(listing):
        with open(listing, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#"):
                    rels.append(line.split()[0])
    else:
        for name in sorted(os.listdir(root)):
            if os.path.exists(os.path.join(root, name, ".git")):
                rels.append(name)
    keep = []
    for rel in rels:
        d = os.path.normpath(os.path.join(root, rel))
        if os.path.exists(os.path.join(d, ".git")):
            keep.append(rel)
        elif rel != ".":
            skipped.append("%s: listed, but it is not a git repo here" % rel)
    return keep, skipped


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", required=True)
    ap.add_argument("--repos-file")
    ap.add_argument("--protect")
    ap.add_argument("--no-protect-list", action="store_true")
    ap.add_argument("--protect-path", action="append", default=[])
    ap.add_argument("--out", required=True)
    ap.add_argument("--no-fetch", action="store_true")
    ap.add_argument("--no-gh", action="store_true")
    ap.add_argument("--all-lines", action="store_true")
    ap.add_argument("--added-lines-check", default=lib.default_lines_check())
    ap.add_argument("--claude-dir", default=os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"))
    ap.add_argument("--fresh-days", type=float, default=7)
    ap.add_argument("--live-minutes", type=float, default=10)
    args = ap.parse_args(argv)

    def usage(msg):
        print("classify_worktrees: " + msg, file=sys.stderr)
        return 2

    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        return usage("--root is not a folder: %s" % root)
    if bool(args.protect) == bool(args.no_protect_list):
        return usage("give --protect FILE (the session sweep), or --no-protect-list, not both and not neither")
    protect = set()
    if args.protect:
        try:
            protect, warnings = lib.load_protect(args.protect)
        except (OSError, ValueError) as e:
            return usage("cannot read the protect list: %s" % e)
        for w in warnings:
            print("WARNING: " + w, file=sys.stderr)
        if not protect:
            print("WARNING: protect list holds 0 paths", file=sys.stderr)
    for p in args.protect_path + [os.getcwd()]:
        protect |= {os.path.abspath(p), os.path.realpath(p)}
    if not os.path.isfile(args.added_lines_check):
        return usage("added-lines-check.sh not found at %s (it ships beside this script)"
                     % args.added_lines_check)
    try:
        rels, skipped = child_repos(root, args.repos_file)
    except OSError as e:
        return usage("cannot read the repo list: %s" % e)
    if not rels:
        return usage("no git repo found under %s" % root)
    try:
        procs = lib.process_table()
    except lib.LivenessError as e:
        print("WARNING: %s: every row is UNKNOWN" % e, file=sys.stderr)
        procs = None
    ctx = dict(protect=protect, claude_dir=args.claude_dir, now=time.time(), procs=procs,
               live_s=args.live_minutes * 60, fresh_s=args.fresh_days * 86400, gh=not args.no_gh,
               all_lines=args.all_lines, lines_check=args.added_lines_check)

    rows = []
    for rel in rels:
        repo_dir = os.path.normpath(os.path.join(root, rel))
        repo_error, default, slug = "", "", ""
        try:
            worktrees = lib.list_worktrees(repo_dir)
        except lib.GitError as e:
            skipped.append("%s: cannot list worktrees: %s" % (rel, e))
            continue
        if not worktrees:
            continue
        try:
            if not args.no_fetch:
                lib.git(repo_dir, "fetch", "--quiet", "--prune", "origin", optional_locks=True)
            default = lib.default_branch(repo_dir)
            slug = github_slug(repo_dir)
        except lib.GitError as e:
            repo_error = "repo: %s" % e
        for wt in worktrees:
            rows.append(classify_one(rel, repo_dir, wt, default, slug, ctx, repo_error))

    tmp = args.out + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8", newline="") as fh:
            fh.write("\t".join(lib.TSV_COLUMNS) + "\n")
            for r in rows:
                fh.write("\t".join(lib.clean_field(r[c]) for c in lib.TSV_COLUMNS) + "\n")
        os.replace(tmp, args.out)
    except OSError as e:
        return usage("cannot write %s: %s" % (args.out, e))

    print("# worktrees: %d  repos: %d  fetch: %s  table: %s"
          % (len(rows), len(rels), "no" if args.no_fetch else "yes", args.out))
    print("verdict\tcount")
    for verdict, n in sorted(Counter(r["verdict"] for r in rows).items(), key=lambda kv: (-kv[1], kv[0])):
        print("%s\t%d" % (verdict, n))
    print("\nrepo\tverdict\tcount")
    for (repo, verdict), n in sorted(Counter((r["repo"], r["verdict"]) for r in rows).items()):
        print("%s\t%s\t%d" % (repo, verdict, n))
    for s in skipped:
        print("SKIPPED: " + s, file=sys.stderr)
    unknown = [r for r in rows if r["verdict"] == "UNKNOWN"]
    for r in unknown:
        print("UNKNOWN: %s: %s" % (r["path"], r["note"]), file=sys.stderr)
    return 1 if unknown or skipped else 0


if __name__ == "__main__":
    sys.exit(main())
