"""classify_worktrees.py: one positive control per verdict, on real throwaway git repos."""
import json
import os
import stat
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sandbox import Sandbox  # noqa: E402


@pytest.fixture()
def sb(tmp_path):
    return Sandbox(tmp_path)


def estate(sb):
    """One worktree per verdict. Returns the worktree paths by name."""
    w = {}
    w["anc"] = sb.worktree("anc")                                  # no commits: ancestor of main
    w["squash"] = sb.worktree("squash")                            # pushed, squash-merged, remote deleted
    sb.commit(w["squash"], "feature.txt", "alpha feature line\nbeta feature line\n", "feat")
    sb.push(w["squash"], "squash")
    w["localonly"] = sb.worktree("localonly")                      # unique work, on no remote
    sb.commit(w["localonly"], "local.txt", "only here line\n", "local")
    w["dirty"] = sb.worktree("dirty")
    with open(os.path.join(w["dirty"], "scratch.txt"), "w") as fh:
        fh.write("uncommitted\n")
    w["protected"] = sb.worktree("protected")                      # would be LOCAL-ONLY without the list
    sb.commit(w["protected"], "p.txt", "protected line\n", "p")
    w["fresh"] = sb.worktree("fresh")
    sb.commit(w["fresh"], "f.txt", "fresh line\n", "f", old=False)
    w["freshlog"] = sb.worktree("freshlog")                        # old commit, transcript 3 days old
    sb.transcript(w["freshlog"], 3 * 86400)
    w["detached"] = sb.worktree("detached", detach=True)
    sb.commit(w["detached"], "d.txt", "detached line\n", "d")
    w["detanc"] = sb.worktree("detanc", detach=True)
    w["gone"] = sb.worktree("gone")                                # pushed, remote deleted, NOT landed
    sb.commit(w["gone"], "g.txt", "gone unique line\n", "g")
    sb.push(w["gone"], "gone")
    w["pushed"] = sb.worktree("pushed")
    sb.commit(w["pushed"], "u.txt", "pushed unique line\n", "u")
    sb.push(w["pushed"], "pushed")
    w["locked"] = sb.worktree("locked")
    sb.git(sb.root, "worktree", "lock", w["locked"])
    w["live"] = sb.worktree("live")
    sb.transcript(w["live"], 60)
    w["localup"] = sb.worktree("localup")                          # upstream is a LOCAL branch
    sb.commit(w["localup"], "lu.txt", "local upstream line\n", "lu")
    sb.git(w["localup"], "branch", "--set-upstream-to=main")
    # Squash-merge "squash" onto main, then delete both remote branches.
    sb.land_on_main("feature.txt", "alpha feature line\nbeta feature line\n")
    sb.delete_remote("squash")
    sb.delete_remote("gone")
    return w


def test_every_verdict_has_a_positive_control(sb):
    w = estate(sb)
    protect = json.dumps([{"name": "s", "alive": True, "cwd": os.path.join(w["protected"], "docs"), "worktree": ""}])
    rc, rows, so, se, _ = sb.classify(protect=protect)
    assert rc == 0, se
    got = {k: r["verdict"] for k, r in rows.items()}
    assert got == {
        "anc": "MERGED-ancestor",
        "squash": "MERGED-lines-landed",
        "localonly": "LOCAL-ONLY-work",
        "dirty": "DIRTY-review",
        "protected": "KEEP-SESSION",
        "fresh": "KEEP-fresh",
        "freshlog": "KEEP-fresh",
        "detached": "LOCAL-ONLY-work",
        "detanc": "MERGED-ancestor",
        "gone": "LOCAL-ONLY-work",
        "pushed": "pushed-unmerged",
        "locked": "KEEP-locked",
        "live": "KEEP-LIVE",
        "localup": "LOCAL-ONLY-work",
    }
    assert rows["squash"]["upstream"] == "GONE" and rows["squash"]["lines"] == "landed"
    assert rows["gone"]["upstream"] == "GONE" and rows["gone"]["lines"] == "MISSING"
    assert rows["localonly"]["upstream"] == "NO-UPSTREAM"
    assert rows["detached"]["upstream"] == "DETACHED" and rows["detached"]["branch"] == "(detached)"
    assert rows["pushed"]["upstream"] == "pushed" and rows["pushed"]["ahead"] == "1"
    assert rows["anc"]["ancestor"] == "yes" and rows["pushed"]["ancestor"] == "no"
    assert rows["dirty"]["dirty"] == "1"
    assert rows["localup"]["upstream"].startswith("NO-UPSTREAM")
    assert len(rows["anc"]["head"]) == 40
    # The main checkout is never a row.
    assert all(r["path"] != sb.root for r in rows.values())
    # Grouped summary names each verdict with its count.
    assert "LOCAL-ONLY-work\t4" in so and "MERGED-ancestor\t2" in so


def test_unpushed_commits_past_a_live_upstream_are_local_only(sb):
    wt = sb.worktree("ahead")
    sb.commit(wt, "a.txt", "first line\n", "a")
    sb.push(wt, "ahead")
    sb.commit(wt, "b.txt", "second unpushed line\n", "b")
    rc, rows, _, _, _ = sb.classify()
    assert rows["ahead"]["upstream"] == "UNPUSHED:1"
    assert rows["ahead"]["verdict"] == "LOCAL-ONLY-work"


def test_head_on_origin_under_another_ref_is_pushed_unmerged(sb):
    wt = sb.worktree("other")
    sha = sb.commit(wt, "o.txt", "other ref line\n", "o")
    sb.git(wt, "push", "-q", "origin", sha + ":refs/heads/elsewhere")
    sb.git(sb.root, "fetch", "-q", "origin")
    rc, rows, _, _, _ = sb.classify()
    assert rows["other"]["upstream"] == "NO-UPSTREAM(onOrigin)"
    assert rows["other"]["verdict"] == "pushed-unmerged"


def test_live_process_in_the_worktree_is_keep_live(sb):
    wt = sb.worktree("proc")
    p = subprocess.Popen(["sleep", "30"], cwd=wt)
    try:
        rc, rows, _, _, _ = sb.classify()
    finally:
        p.kill()
        p.wait()
    assert rows["proc"]["verdict"] == "KEEP-LIVE"


def test_hidden_skip_worktree_edit_counts_as_dirty(sb):
    wt = sb.worktree("hidden")
    sb.git(wt, "update-index", "--skip-worktree", "README.md")
    with open(os.path.join(wt, "README.md"), "a") as fh:
        fh.write("hidden edit\n")
    rc, rows, _, _, _ = sb.classify()
    assert rows["hidden"]["verdict"] == "DIRTY-review"
    assert "README.md" in rows["hidden"]["note"]


def test_ignored_non_cache_files_are_counted(sb):
    sb.commit(sb.root, ".gitignore", "*.out\n__pycache__/\n", "ignore")
    sb.git(sb.root, "push", "-q", "origin", "main")
    wt = sb.worktree("ign")
    os.makedirs(os.path.join(wt, "__pycache__"))
    for name in ("results.out", "__pycache__/x.pyc"):
        with open(os.path.join(wt, name), "w") as fh:
            fh.write("x")
    rc, rows, _, _, _ = sb.classify()
    assert rows["ign"]["ignored"] == "1"
    assert "ignored data: results.out" in rows["ign"]["note"]
    assert rows["ign"]["verdict"] == "MERGED-ancestor"


def test_failed_lines_check_is_unknown_never_clean(sb, tmp_path):
    wt = sb.worktree("needslines")
    sb.commit(wt, "n.txt", "needs lines\n", "n")
    stub = tmp_path / "alc.sh"
    stub.write_text("#!/usr/bin/env bash\necho 'HEAD: ERROR boom'\nexit 2\n")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    rc, rows, _, _, _ = sb.classify("--added-lines-check", str(stub))
    assert rows["needslines"]["verdict"] == "UNKNOWN"
    assert rc == 1


def test_lines_check_that_says_landed_but_exits_nonzero_is_unknown(sb, tmp_path):
    wt = sb.worktree("liar")
    sb.commit(wt, "n.txt", "needs lines\n", "n")
    stub = tmp_path / "alc.sh"
    stub.write_text("#!/usr/bin/env bash\necho 'HEAD: added 1, missing 0, verdict landed'\nexit 3\n")
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    rc, rows, _, _, _ = sb.classify("--added-lines-check", str(stub))
    assert rows["liar"]["verdict"] == "UNKNOWN"


def test_repo_without_a_default_branch_is_unknown(sb):
    sb.worktree("orphaned")
    sb.git(sb.root, "remote", "remove", "origin")
    rc, rows, _, se, _ = sb.classify("--no-fetch")
    assert rows["orphaned"]["verdict"] == "UNKNOWN"
    assert rc == 1


def test_fetch_failure_is_unknown(sb):
    sb.worktree("nofetch")
    sb.git(sb.root, "remote", "set-url", "origin", os.path.join(sb.tmp, "missing.git"))
    rc, rows, _, _, _ = sb.classify()
    assert rows["nofetch"]["verdict"] == "UNKNOWN"
    assert rc == 1


def test_protect_list_is_required_and_fails_closed(sb, tmp_path):
    sb.worktree("x")
    out = str(tmp_path / "o.tsv")
    rc, _, se = sb.run("classify_worktrees.py", "--root", sb.root, "--out", out, "--no-gh")
    assert rc == 2 and "protect" in se.lower()
    bad = tmp_path / "bad.json"
    bad.write_text("{not json and not paths")
    rc, _, se = sb.run("classify_worktrees.py", "--root", sb.root, "--out", out, "--no-gh", "--protect", str(bad))
    assert rc == 2
    assert not os.path.exists(out)
    rc, _, se = sb.run("classify_worktrees.py", "--root", sb.root, "--out", out, "--no-gh",
                       "--protect", str(tmp_path / "absent.json"))
    assert rc == 2


def test_protect_list_accepts_plain_paths(sb, tmp_path):
    wt = sb.worktree("plain")
    rc, rows, _, _, _ = sb.classify(protect=wt + "\n")
    assert rows["plain"]["verdict"] == "KEEP-SESSION"


def test_child_repos_from_list_file_and_from_subfolders(tmp_path):
    parent = Sandbox(tmp_path)
    child = Sandbox(tmp_path, name="ws/child-a")
    child.worktree("cw")
    parent.worktree("pw")
    # Fallback: immediate subfolders with .git.
    rc, rows, _, _, _ = parent.classify()
    assert {"cw", "pw"} <= set(rows)
    assert rows["cw"]["repo"] == "child-a" and rows["pw"]["repo"] == "."
    # A list file wins: only the repos it names (plus the root).
    os.makedirs(os.path.join(parent.root, "scripts"))
    with open(os.path.join(parent.root, "scripts", "child-repos.txt"), "w") as fh:
        fh.write("# comment\n\nnot-there extra-field\n")
    rc, rows, _, se, _ = parent.classify()
    assert set(rows) == {"pw"}
    assert "not-there" in se


def test_decide_order_first_match_wins():
    import classify_worktrees as cw
    base = dict(errors=[], protected=False, live=False, locked=False, dirty=0, fresh=False,
                ancestor=False, lines="-", pushed=False)
    assert cw.decide(dict(base, errors=["x"], ancestor=True)) == "UNKNOWN"
    assert cw.decide(dict(base, protected=True, errors=["x"], live=True)) == "KEEP-SESSION"
    assert cw.decide(dict(base, live=True, locked=True, dirty=2, ancestor=True)) == "KEEP-LIVE"
    assert cw.decide(dict(base, locked=True, dirty=2)) == "KEEP-locked"
    assert cw.decide(dict(base, dirty=2, fresh=True, ancestor=True)) == "DIRTY-review"
    assert cw.decide(dict(base, fresh=True, ancestor=True)) == "KEEP-fresh"
    assert cw.decide(dict(base, ancestor=True, pushed=True)) == "MERGED-ancestor"
    assert cw.decide(dict(base, lines="landed", pushed=True)) == "MERGED-lines-landed"
    assert cw.decide(dict(base, lines="MISSING", pushed=True)) == "pushed-unmerged"
    assert cw.decide(dict(base, lines="UNVERIFIED")) == "LOCAL-ONLY-work"
    assert cw.decide(dict(base, lines="ERROR", pushed=True)) == "UNKNOWN"


def test_pr_tags():
    import classify_worktrees as cw
    prs = [{"number": 7, "state": "MERGED", "baseRefName": "main", "headRefOid": "abc"},
           {"number": 9, "state": "OPEN", "baseRefName": "staging", "headRefOid": "zzz"}]
    assert cw.pr_tags(prs, "abc", "main") == "#7:M:tip,#9:O:base=staging:old"
    assert cw.pr_tags([], "abc", "main") == "none"


def test_worktree_added_today_from_an_old_commit_is_fresh(sb):
    sb.worktree("snapshot", detach=True, created_days_ago=0)       # a review snapshot made minutes ago
    sb.worktree("oldone", detach=True)                              # control: same commit, added 40 days ago
    rc, rows, _, _, _ = sb.classify()
    assert rows["snapshot"]["verdict"] == "KEEP-fresh"
    assert rows["oldone"]["verdict"] == "MERGED-ancestor"


def test_work_on_another_remote_only_is_local_only(sb, tmp_path):
    fork = str(tmp_path / "fork.git")
    sb.git(sb.tmp, "init", "-q", "--bare", "-b", "main", fork)
    sb.git(sb.root, "remote", "add", "fork", fork)
    wt = sb.worktree("forked")
    sb.commit(wt, "fk.txt", "fork only line\n", "fk")
    sb.git(wt, "push", "-q", "-u", "fork", "forked")              # upstream = fork/forked, not origin
    other = sb.worktree("forkref")
    sha = sb.commit(other, "fr.txt", "fork ref line\n", "fr")
    sb.git(other, "push", "-q", "fork", sha + ":refs/heads/elsewhere")
    rc, rows, _, _, _ = sb.classify()
    assert rows["forked"]["upstream"] == "NO-UPSTREAM(not-origin)"
    assert rows["forked"]["verdict"] == "LOCAL-ONLY-work"
    assert rows["forkref"]["verdict"] == "LOCAL-ONLY-work"


def test_real_sweep_output_shape_is_accepted(sb, tmp_path):
    """The protect loader reads what session-status-sweep's sweep_sessions.py --json really prints."""
    import json as _json
    import subprocess as _sp
    sweep = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "..",
                                          "session-status-sweep", "scripts", "sweep_sessions.py"))
    wt = sb.worktree("held")
    sessions = os.path.join(sb.claude, "sessions")
    os.makedirs(sessions)
    with open(os.path.join(sessions, "%d.json" % os.getpid()), "w") as fh:
        _json.dump({"pid": os.getpid(), "sessionId": "s-1", "name": "t", "cwd": wt}, fh)
    env = dict(sb.env, CLAUDE_CONFIG_DIR=sb.claude)
    out = _sp.run([sys.executable, sweep, "--json"], env=env, capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    rc, rows, _, se, _ = sb.classify(protect=out.stdout)
    assert rows["held"]["verdict"] == "KEEP-SESSION", se
