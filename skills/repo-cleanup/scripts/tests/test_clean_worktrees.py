"""clean_worktrees.py: each batch, the re-checks, and the things it must never do."""
import builtins
import io
import os
import shutil
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sandbox import SCRIPTS, Sandbox  # noqa: E402

sys.path.insert(0, SCRIPTS)
import clean_worktrees as cw  # noqa: E402


@pytest.fixture()
def sb(tmp_path):
    return Sandbox(tmp_path)


def branches(sb):
    return set(sb.git(sb.root, "branch", "--format=%(refname:short)").split())


def remote_sha(sb, ref):
    out = sb.git(sb.root, "ls-remote", "origin", "refs/heads/" + ref)
    return out.split()[0] if out else ""


def log_text(sb):
    with open(os.path.join(sb.tmp, "clean.log"), encoding="utf-8") as fh:
        return fh.read()


def make(sb, kind, name=None):
    name = name or kind
    wt = sb.worktree(name)
    if kind == "anc":
        # batch A deletes a merged branch only when it tracks the default branch (or its upstream is gone)
        sb.git(wt, "branch", "--set-upstream-to=origin/main", name)
        return wt
    sha = sb.commit(wt, name + ".txt", "line for %s\n" % name, name)
    if kind == "squash":
        sb.push(wt, name)
        sb.land_on_main(name + ".txt", "line for %s\n" % name)
        sb.delete_remote(name)
    elif kind == "pushed":
        sb.push(wt, name)
    assert sha
    return wt


def test_dry_run_is_the_default_and_changes_nothing(sb):
    wt = make(sb, "anc")
    _, rows, _, _, tsv = sb.classify()
    assert rows["anc"]["verdict"] == "MERGED-ancestor"
    rc, so, se = sb.clean(tsv, "A")
    assert rc == 0, se
    assert "WOULD-REMOVE" in so
    assert os.path.isdir(wt) and "anc" in branches(sb)


def test_batch_a_removes_worktree_and_deletes_branch(sb):
    wt = make(sb, "anc")
    head = sb.git(wt, "rev-parse", "HEAD")
    _, _, _, _, tsv = sb.classify()
    rc, so, se = sb.clean(tsv, "A", "--execute")
    assert rc == 0, so + se
    assert not os.path.exists(wt)
    assert "anc" not in branches(sb)
    text = log_text(sb)
    assert "REMOVED" in text and head in text and "BRANCH-DELETED" in text


def test_batch_b_removes_worktree_keeps_branch(sb):
    wt = make(sb, "squash")
    _, rows, _, _, tsv = sb.classify()
    assert rows["squash"]["verdict"] == "MERGED-lines-landed"
    rc, so, se = sb.clean(tsv, "B", "--execute")
    assert rc == 0, so + se
    assert not os.path.exists(wt) and "squash" in branches(sb)


def test_batch_c_is_a_dry_run_that_pushes_and_removes_nothing(sb):
    wt = make(sb, "local")
    _, rows, _, _, tsv = sb.classify()
    assert rows["local"]["verdict"] == "LOCAL-ONLY-work"
    rc, so, se = sb.clean(tsv, "C", "--allow-publish")
    assert rc == 0, so + se
    assert "WOULD-PUBLISH" in so and "WOULD-BACKUP" in so and "WOULD-REMOVE" in so
    assert remote_sha(sb, "sync-backup/local-tester-20260101") == ""
    assert os.path.isdir(wt) and "local" in branches(sb)


def test_batch_c_never_overwrites_a_different_backup(sb):
    wt = make(sb, "local")
    other = sb.git(sb.root, "rev-parse", "origin/main")
    sb.git(sb.root, "push", "-q", "origin", other + ":refs/heads/sync-backup/local-tester-20260101")
    _, _, _, _, tsv = sb.classify()
    rc, so, se = sb.clean(tsv, "C", "--allow-publish")
    assert rc == 1 and os.path.isdir(wt)
    assert remote_sha(sb, "sync-backup/local-tester-20260101") == other
    assert "KEEP" in so and "already exists at another commit" in so


def test_batch_c_refuses_an_existing_backup_name_and_the_retry_path_is_batch_d(sb):
    wt = make(sb, "local")
    head = sb.git(wt, "rev-parse", "HEAD")
    _, rows, _, _, tsv = sb.classify()
    assert rows["local"]["verdict"] == "LOCAL-ONLY-work"
    # An earlier run pushed the backup, then stopped before the remove.
    sb.git(wt, "push", "-q", "origin", head + ":refs/heads/sync-backup/local-tester-20260101")
    rc, so, se = sb.clean(tsv, "C", "--allow-publish")
    assert rc == 1 and os.path.isdir(wt)                 # a NEW branch only: an existing name is refused
    assert "already exists at HEAD" in so
    assert remote_sha(sb, "sync-backup/local-tester-20260101") == head
    # The documented retry: classify again; the work is on origin, so it is batch D now.
    _, rows, _, _, tsv = sb.classify()
    assert rows["local"]["verdict"] == "pushed-unmerged"
    rc, so, se = sb.clean(tsv, "D", "--execute")
    assert rc == 0, so + se
    assert not os.path.exists(wt) and "local" in branches(sb)


def test_batch_c_backup_branch_name_for_slash_and_detached(sb):
    wt = sb.worktree("det", detach=True)
    head = sb.commit(wt, "d.txt", "detached line\n", "d")
    path = sb.wt_path("slashy")
    sb.git(sb.root, "worktree", "add", "-q", "--no-track", "-b", "feat/slashy", path, "origin/main")
    sb.backdate(path, 40)
    sb.commit(path, "s.txt", "slashy line\n", "s")
    _, _, _, _, tsv = sb.classify()
    rc, so, se = sb.clean(tsv, "C", "--allow-publish")
    assert rc == 0, so + se
    assert "would push origin/sync-backup/detached-%s-tester-20260101" % head[:12] in so
    assert "would push origin/sync-backup/feat-slashy-tester-20260101" in so
    assert os.path.isdir(wt) and os.path.isdir(path)


def test_batch_d_removes_and_keeps_branch(sb):
    wt = make(sb, "pushed")
    _, rows, _, _, tsv = sb.classify()
    assert rows["pushed"]["verdict"] == "pushed-unmerged"
    rc, so, se = sb.clean(tsv, "D", "--execute")
    assert rc == 0, so + se
    assert not os.path.exists(wt) and "pushed" in branches(sb)


def test_batch_d_keeps_when_the_remote_branch_went_away(sb):
    wt = make(sb, "pushed")
    _, _, _, _, tsv = sb.classify()
    # Deleted on the remote after the classification; the local tracking ref is stale.
    sb.git(sb.tmp, "--git-dir", sb.origin, "update-ref", "-d", "refs/heads/pushed")
    rc, so, se = sb.clean(tsv, "D", "--execute")
    assert rc == 1
    assert os.path.isdir(wt)
    assert "KEEP" in so and "remote" in so


@pytest.mark.parametrize("spoil", ["dirty", "moved", "sequencer", "live", "ignored", "hidden", "locked"])
def test_recheck_keeps_an_item_that_changed_since_classification(sb, spoil):
    sb.commit(sb.root, ".gitignore", "*.out\n", "ignore")
    sb.git(sb.root, "push", "-q", "origin", "main")
    wt = make(sb, "anc")
    _, rows, _, _, tsv = sb.classify()
    assert rows["anc"]["verdict"] == "MERGED-ancestor"
    if spoil == "dirty":
        open(os.path.join(wt, "new.txt"), "w").write("x\n")
    elif spoil == "moved":
        sb.commit(wt, "late.txt", "late line\n", "late")
    elif spoil == "sequencer":
        gd = sb.git(wt, "rev-parse", "--absolute-git-dir")
        open(os.path.join(gd, "MERGE_HEAD"), "w").write(sb.git(wt, "rev-parse", "HEAD") + "\n")
    elif spoil == "live":
        sb.transcript(wt, 30)
    elif spoil == "ignored":
        open(os.path.join(wt, "data.out"), "w").write("x\n")
    elif spoil == "hidden":
        sb.git(wt, "update-index", "--assume-unchanged", "README.md")
    elif spoil == "locked":
        sb.git(sb.root, "worktree", "lock", wt)
    rc, so, se = sb.clean(tsv, "A", "--execute")
    assert rc == 1, so + se
    assert os.path.isdir(wt) and "anc" in branches(sb)
    assert "KEEP" in so
    if spoil == "ignored":
        rc, so, se = sb.clean(tsv, "A", "--execute", "--allow-ignored")
        assert rc == 0 and not os.path.exists(wt)


def test_exclude_list_strikes_items_and_a_typo_is_a_usage_error(sb, tmp_path):
    keep = make(sb, "anc", "keepme")
    go = make(sb, "anc", "goaway")
    _, _, _, _, tsv = sb.classify()
    ex = tmp_path / "exclude.txt"
    ex.write_text(keep + "\n")
    rc, so, se = sb.clean(tsv, "A", "--execute", "--exclude", str(ex))
    assert rc == 0, so + se
    assert os.path.isdir(keep) and not os.path.exists(go)
    ex.write_text(keep + "-typo\n")
    rc, so, se = sb.clean(tsv, "A", "--execute", "--exclude", str(ex))
    assert rc == 2
    assert os.path.isdir(keep)


def test_only_rows_of_the_batch_verdict_are_touched(sb):
    wts = {k: make(sb, k) for k in ("anc", "squash", "local", "pushed")}
    prot = sb.worktree("prot")
    _, rows, _, _, tsv = sb.classify(protect=prot + "\n")
    assert rows["prot"]["verdict"] == "KEEP-SESSION"
    rc, so, se = sb.clean(tsv, "D", "--execute")
    assert rc == 0, so + se
    assert not os.path.exists(wts["pushed"])
    for k in ("anc", "squash", "local"):
        assert os.path.isdir(wts[k])
    for batch in "AB":
        sb.clean(tsv, batch, "--execute")
    assert os.path.isdir(prot)


def test_protect_list_is_rechecked_at_clean_time(sb, tmp_path):
    wt = make(sb, "anc")
    _, _, _, _, tsv = sb.classify()
    pf = tmp_path / "p.txt"
    pf.write_text(wt + "\n")
    rc, so, se = sb.clean(tsv, "A", "--execute", "--protect", str(pf))
    assert rc == 1 and os.path.isdir(wt)


def test_rerun_after_success_reports_gone_and_exits_zero(sb):
    make(sb, "anc")
    _, _, _, _, tsv = sb.classify()
    assert sb.clean(tsv, "A", "--execute")[0] == 0
    rc, so, se = sb.clean(tsv, "A", "--execute")
    assert rc == 0 and "GONE" in so


def test_proven_dirty_needs_approval_and_identical_content_on_main(sb, tmp_path):
    same = sb.worktree("same", detach=True)
    diff = sb.worktree("diff", detach=True)
    notapproved = sb.worktree("notapproved", detach=True)
    sb.land_on_main("fix.txt", "the fix line\n")
    for wt in (same, notapproved):
        open(os.path.join(wt, "fix.txt"), "w").write("the fix line\n")
    open(os.path.join(diff, "fix.txt"), "w").write("a different line\n")
    _, rows, _, _, tsv = sb.classify()
    assert rows["same"]["verdict"] == "DIRTY-review"
    ap = tmp_path / "approved.txt"
    ap.write_text(same + "\n" + diff + "\n")
    rc, so, se = sb.clean(tsv, "DIRTY", "--approved", str(ap))              # the dry run shows the proofs
    assert rc == 1                                                           # diff is kept
    lines = so.splitlines()
    assert any(l.startswith("PROOF") and same in l for l in lines)
    assert any(l.startswith("WOULD-REMOVE") and same in l for l in lines)
    assert any(l.startswith("KEEP") and diff in l for l in lines)
    assert not any(notapproved in l for l in lines if not l.startswith("#"))
    for wt in (same, diff, notapproved):
        assert os.path.isdir(wt)
    # No approval file: usage error.
    rc, so, se = sb.clean(tsv, "DIRTY")
    assert rc == 2 and os.path.isdir(notapproved)


def test_dirty_batch_never_forces_a_worktree_with_unpushed_commits(sb, tmp_path):
    wt = sb.worktree("work", detach=True)
    sb.commit(wt, "only.txt", "only here\n", "only")
    sb.land_on_main("fix.txt", "the fix line\n")
    open(os.path.join(wt, "fix.txt"), "w").write("the fix line\n")
    _, _, _, _, tsv = sb.classify()
    ap = tmp_path / "approved.txt"
    ap.write_text(wt + "\n")
    rc, so, se = sb.clean(tsv, "DIRTY", "--approved", str(ap))
    assert rc == 1 and os.path.isdir(wt) and "KEEP" in so and "WOULD-REMOVE" not in so


def test_bad_inputs_are_usage_errors(sb, tmp_path):
    make(sb, "anc")
    _, _, _, _, tsv = sb.classify()
    assert sb.clean(str(tmp_path / "none.tsv"), "A")[0] == 2
    bad = tmp_path / "bad.tsv"
    bad.write_text("repo\tpath\nx\ty\n")
    assert sb.clean(str(bad), "A")[0] == 2
    assert sb.clean(tsv, "Z")[0] == 2
    # A truncated row is a read error, not a skipped row.
    lines = open(tsv).read().splitlines()
    short = tmp_path / "short.tsv"
    short.write_text(lines[0] + "\n" + "\t".join(lines[1].split("\t")[:5]) + "\n")
    assert sb.clean(str(short), "A")[0] == 2
    # An old table is refused.
    old = os.path.getmtime(tsv) - 3 * 86400
    os.utime(tsv, (old, old))
    rc, so, se = sb.clean(tsv, "A")
    assert rc == 2 and "old" in se


def test_sync_backup_branch_is_never_deleted(sb):
    path = sb.wt_path("bk")
    sb.git(sb.root, "worktree", "add", "-q", "--no-track", "-b", "sync-backup/bk", path, "origin/main")
    sb.backdate(path, 40)
    _, rows, _, _, tsv = sb.classify()
    assert rows["bk"]["verdict"] == "MERGED-ancestor"
    rc, so, se = sb.clean(tsv, "A", "--execute")
    assert "sync-backup/bk" in branches(sb)
    assert rc == 0 and "BRANCH-STAYS" in so


def dirty_case(sb, tmp_path, name, spoil):
    """A detached worktree whose only dirty file equals main, then spoiled. Returns (rc, out, wt)."""
    sb.land_on_main("tool.sh", "the fix line\n")
    wt = sb.worktree(name, detach=True)                  # at the new main: tool.sh is tracked here
    spoil(wt)
    _, rows, _, _, tsv = sb.classify()
    assert rows[name]["verdict"] == "DIRTY-review"
    ap = tmp_path / "approved.txt"
    ap.write_text(wt + "\n")
    rc, so, se = sb.clean(tsv, "DIRTY", "--approved", str(ap))
    return rc, so + se, wt


def test_dirty_proof_reads_the_index_not_only_the_file_on_disk(sb, tmp_path):
    def staged_then_reverted(wt):
        open(os.path.join(wt, "tool.sh"), "w").write("unique staged work\n")
        sb.git(wt, "add", "tool.sh")
        open(os.path.join(wt, "tool.sh"), "w").write("the fix line\n")     # disk equals main again
    rc, out, wt = dirty_case(sb, tmp_path, "staged", staged_then_reverted)
    assert rc == 1 and os.path.isdir(wt), out
    assert "staged change" in out


def test_dirty_proof_reads_the_file_mode(sb, tmp_path):
    rc, out, wt = dirty_case(sb, tmp_path, "mode", lambda wt: os.chmod(os.path.join(wt, "tool.sh"), 0o755))
    assert rc == 1 and os.path.isdir(wt), out
    assert "mode" in out


def test_dirty_proof_keeps_a_staged_new_file_that_was_deleted_on_disk(sb, tmp_path):
    def staged_add_then_rm(wt):
        open(os.path.join(wt, "new.txt"), "w").write("only in the index\n")
        sb.git(wt, "add", "new.txt")
        os.remove(os.path.join(wt, "new.txt"))
    rc, out, wt = dirty_case(sb, tmp_path, "addrm", staged_add_then_rm)
    assert rc == 1 and os.path.isdir(wt), out


def test_dirty_proof_accepts_a_staged_copy_that_equals_main(sb, tmp_path):
    """Positive control for the KEEP cases above: staged AND equal to main is provable (dry run)."""
    wt = sb.worktree("stagedsame", detach=True)
    sb.land_on_main("fix.txt", "the fix line\n")
    open(os.path.join(wt, "fix.txt"), "w").write("the fix line\n")
    sb.git(wt, "add", "fix.txt")
    _, _, _, _, tsv = sb.classify()
    ap = tmp_path / "approved.txt"
    ap.write_text(wt + "\n")
    rc, so, se = sb.clean(tsv, "DIRTY", "--approved", str(ap))
    assert rc == 0, so + se
    assert "WOULD-REMOVE" in so and os.path.isdir(wt)


def test_protect_choice_is_required(sb):
    wt = make(sb, "anc")
    _, _, _, _, tsv = sb.classify()
    rc, so, se = sb.clean(tsv, "A", "--execute", "--no-protect")
    assert rc == 2 and "protect" in se
    assert os.path.isdir(wt)


def test_batch_a_never_deletes_the_default_branch(sb):
    sb.git(sb.root, "checkout", "-q", "--detach")        # free the name "main" for a linked worktree
    path = sb.wt_path("onmain")
    sb.git(sb.root, "worktree", "add", "-q", path, "main")
    sb.backdate(path, 40)
    _, rows, _, _, tsv = sb.classify()
    assert rows["onmain"]["verdict"] == "MERGED-ancestor"
    rc, so, se = sb.clean(tsv, "A", "--execute")
    assert not os.path.exists(path)
    assert "main" in branches(sb)
    assert rc == 0 and "BRANCH-STAYS" in so


def test_batch_a_keeps_a_merged_branch_inside_the_30_day_window(sb):
    wt = sb.worktree("recent")
    sb.commit(wt, "r.txt", "recent line\n", "recent", days=10)
    sb.git(wt, "push", "-q", "origin", "recent:main")    # a fast-forward merge to main
    sb.git(sb.root, "fetch", "-q", "origin")
    _, rows, _, _, tsv = sb.classify()
    assert rows["recent"]["verdict"] == "MERGED-ancestor"
    rc, so, se = sb.clean(tsv, "A", "--execute")
    assert rc == 0, so + se
    assert not os.path.exists(wt)
    assert "recent" in branches(sb) and "BRANCH-FRESH" in so


def test_fetch_failure_at_clean_time_keeps_everything(sb):
    wt = make(sb, "anc")
    _, _, _, _, tsv = sb.classify()
    sb.git(sb.root, "remote", "set-url", "origin", os.path.join(sb.tmp, "missing.git"))
    rc, so, se = sb.clean(tsv, "A", "--execute")
    assert rc == 1 and os.path.isdir(wt)
    assert "nothing removed" in so


def test_rewritten_default_branch_is_seen_before_a_removal(sb):
    """Main is rewound on origin after the classification: the old proof no longer holds."""
    base = sb.git(sb.root, "rev-parse", "origin/main")
    sb.land_on_main("later.txt", "later line\n")
    wt = sb.worktree("onlater", detach=True)             # at the new main tip
    _, rows, _, _, tsv = sb.classify()
    assert rows["onlater"]["verdict"] == "MERGED-ancestor"
    sb.git(sb.tmp, "--git-dir", sb.origin, "update-ref", "refs/heads/main", base)
    rc, so, se = sb.clean(tsv, "A", "--execute")
    assert rc == 1 and os.path.isdir(wt), so + se
    assert "no longer an ancestor" in so


def test_dirty_proof_keeps_a_staged_deletion_with_the_file_still_on_disk(sb, tmp_path):
    rc, out, wt = dirty_case(sb, tmp_path, "rmcached", lambda wt: sb.git(wt, "rm", "-q", "--cached", "tool.sh"))
    assert rc == 1 and os.path.isdir(wt), out
    assert "staged change" in out


def test_dirty_proof_in_a_subfolder_both_ways(sb, tmp_path):
    """A nested path is found on the default branch: equal content is provable, a deletion is kept."""
    sb.land_on_main("nested/dir/tool.sh", "the nested line\n")
    gone = sb.worktree("nestgone", detach=True)
    sb.git(gone, "rm", "-q", "nested/dir/tool.sh")                   # staged deletion of a file main has
    untracked = sb.worktree("nestuntracked", detach=True)
    sb.git(untracked, "checkout", "-q", "--detach", "HEAD~1")        # before the nested file existed
    os.makedirs(os.path.join(untracked, "nested/dir"))
    open(os.path.join(untracked, "nested/dir/tool.sh"), "w").write("the nested line\n")
    _, rows, _, _, tsv = sb.classify()
    assert rows["nestgone"]["verdict"] == "DIRTY-review" and rows["nestuntracked"]["verdict"] == "DIRTY-review"
    assert "nested/dir/tool.sh" in rows["nestuntracked"]["note"]
    ap = tmp_path / "approved.txt"
    ap.write_text(gone + "\n" + untracked + "\n")
    rc, so, se = sb.clean(tsv, "DIRTY", "--approved", str(ap))
    assert rc == 1, so + se
    assert any(l.startswith("KEEP") and gone in l and "staged change" in l for l in so.splitlines())
    assert any(l.startswith("WOULD-REMOVE") and untracked in l for l in so.splitlines())
    assert os.path.isdir(gone) and os.path.isdir(untracked)


def test_default_branch_that_differs_from_the_table_keeps_the_item(sb):
    wt = make(sb, "anc")
    sb.git(sb.root, "push", "-q", "origin", "origin/main:refs/heads/trunk")
    _, _, _, _, tsv = sb.classify()
    sb.git(sb.root, "remote", "set-head", "origin", "trunk")
    rc, so, se = sb.clean(tsv, "A", "--execute")
    assert rc == 1 and os.path.isdir(wt)
    assert "classify again" in so


# ---- spring fold: stricter gates -----------------------------------------------------------

def committed(sb, wt, name, text, msg="c"):
    return sb.commit(wt, name, text, msg)


def test_build_dir_is_ignored_data_and_blocks_removal(sb):
    sb.commit(sb.root, ".gitignore", "build/\n", "ignore")
    sb.git(sb.root, "push", "-q", "origin", "main")
    wt = make(sb, "anc")
    os.makedirs(os.path.join(wt, "build"))
    open(os.path.join(wt, "build", "out.bin"), "w").write("x\n")
    _, rows, _, _, tsv = sb.classify()
    assert rows["anc"]["ignored"] == "1"
    rc, so, se = sb.clean(tsv, "A", "--execute")
    assert rc == 1 and os.path.isdir(wt) and "ignored non-cache" in so
    rc, so, se = sb.clean(tsv, "A", "--execute", "--allow-ignored")
    assert rc == 0 and not os.path.exists(wt)


@pytest.mark.parametrize("name", ["staging", "release/1.0", "develop"])
def test_batch_a_never_deletes_long_lived_branches(sb, name):
    path = sb.wt_path(name.replace("/", "_"))
    sb.git(sb.root, "worktree", "add", "-q", "--no-track", "-b", name, path, "origin/main")
    sb.backdate(path, 40)
    _, rows, _, _, tsv = sb.classify()
    assert rows[os.path.basename(path)]["verdict"] == "MERGED-ancestor"
    rc, so, se = sb.clean(tsv, "A", "--execute")
    assert rc == 0, so + se
    assert not os.path.exists(path) and name in branches(sb) and "BRANCH-STAYS" in so


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any folder")
def test_unreadable_untracked_folder_is_not_removed(sb):
    wt = make(sb, "anc")
    _, rows, _, _, tsv = sb.classify()                    # clean when classified
    assert rows["anc"]["verdict"] == "MERGED-ancestor"
    secret = os.path.join(wt, "locked")
    os.makedirs(secret)
    open(os.path.join(secret, "f.txt"), "w").write("x\n")
    os.chmod(secret, 0)
    try:
        clean_tsv = os.path.join(sb.tmp, "before.tsv")
        shutil.copy(tsv, clean_tsv)                       # the next classify overwrites tsv
        assert sb.classify()[1]["anc"]["verdict"] == "UNKNOWN"
        rc, so, se = sb.clean(clean_tsv, "A", "--execute")
        assert rc == 1 and os.path.isdir(wt)
        assert "KEEP" in so or "FAIL" in so
    finally:
        os.chmod(secret, 0o755)


def test_empty_protect_file_is_a_usage_error_in_both_scripts(sb, tmp_path):
    wt = make(sb, "anc")
    _, _, _, _, tsv = sb.classify()
    empty = tmp_path / "empty.txt"
    empty.write_text("  \n")
    rc, so, se = sb.clean(tsv, "A", "--execute", "--protect", str(empty))
    assert rc == 2 and "protect list is empty" in se and os.path.isdir(wt)
    rc, _, _, se, _ = sb.classify(protect="")
    assert rc == 2 and "protect list is empty" in se
    rc, _, _, se, _ = sb.classify(protect="[]")           # on purpose: allowed, with a warning
    assert rc == 0 and "protect list holds 0 paths" in se


def test_detached_head_in_batch_b_stays_even_when_lines_landed(sb):
    wt = sb.worktree("det", detach=True)
    sb.commit(wt, "d.txt", "detached line\n", "d")
    sb.land_on_main("d.txt", "detached line\n")
    _, rows, _, _, tsv = sb.classify()
    assert rows["det"]["verdict"] == "MERGED-lines-landed"
    rc, so, se = sb.clean(tsv, "B", "--execute")
    assert rc == 1 and os.path.isdir(wt)
    assert "detached HEAD: its commits have no other pointer" in so


def test_fresh_work_stays_in_every_batch(sb, tmp_path):
    wt = sb.worktree("fresh", detach=True)
    sb.land_on_main("fix.txt", "the fix line\n")
    open(os.path.join(wt, "fix.txt"), "w").write("the fix line\n")
    _, rows, _, _, tsv = sb.classify()
    assert rows["fresh"]["verdict"] == "DIRTY-review"
    sb.transcript(wt, 3 * 86400)                          # classified before it, so only the re-check sees it
    ap = tmp_path / "approved.txt"
    ap.write_text(wt + "\n")
    rc, so, se = sb.clean(tsv, "DIRTY", "--approved", str(ap))
    assert rc == 1 and "fresh: transcript" in so and "WOULD-REMOVE" not in so
    rc, so, se = sb.clean(tsv, "DIRTY", "--approved", str(ap), "--fresh-days", "1")
    assert rc == 0 and "WOULD-REMOVE" in so, so + se


def test_fresh_head_commit_stays(sb):
    wt = sb.worktree("newc")
    sb.commit(wt, "n.txt", "new line\n", "n", days=3)
    sb.push(wt, "newc")
    _, _, _, _, tsv = sb.classify("--fresh-days", "1")
    rc, so, se = sb.clean(tsv, "D", "--execute")
    assert rc == 1 and os.path.isdir(wt) and "fresh: HEAD commit" in so


def local_c(sb, name="local"):
    wt = sb.worktree(name)
    sb.commit(wt, name + ".txt", "line\n", name)
    return wt


def test_batch_c_lists_what_it_would_publish_and_needs_the_flag(sb):
    wt = local_c(sb)
    _, _, _, _, tsv = sb.classify()
    rc, so, se = sb.clean(tsv, "C")
    assert rc == 1 and os.path.isdir(wt)
    assert "WOULD-PUBLISH\t" in so and "local.txt" in so and "publish not approved" in so
    assert remote_sha(sb, "sync-backup/local-tester-20260101") == ""


def test_batch_c_with_the_flag_shows_a_clean_verdict_and_pushes_nothing(sb):
    wt = local_c(sb)
    _, _, _, _, tsv = sb.classify()
    rc, so, se = sb.clean(tsv, "C", "--allow-publish")
    assert rc == 0, so + se
    assert "WOULD-PUBLISH" in so and "WOULD-BACKUP" in so
    assert remote_sha(sb, "sync-backup/local-tester-20260101") == "" and os.path.isdir(wt)


def test_batch_c_keeps_a_committed_secret_even_with_the_flag(sb):
    wt = local_c(sb)
    sb.commit(wt, "conf/.ENV", "KEY=1\n", "env")
    _, _, _, _, tsv = sb.classify()
    rc, so, se = sb.clean(tsv, "C", "--allow-publish")
    assert rc == 1 and os.path.isdir(wt) and "sensitive file: conf/.ENV" in so
    assert remote_sha(sb, "sync-backup/local-tester-20260101") == ""


@pytest.mark.parametrize("on,starts", [
    ("on: push\n", True),
    ("on: [push, pull_request]\n", True),
    ("on:\n  create:\n", True),
    ("on:\n  push:\n", True),
    ("on:\n  push:\n    tags: ['v*']\n", True),
    ("on:\n  push:\n    branches: ['**']\n", True),
    ("on:\n  push:\n    branches:\n      - main\n      - 'sync-backup/**'\n", True),
    ("on:\n  push:\n    branches-ignore: ['feat/**']\n", True),
    ("on:\n  pull_request:\n  push:\n    branches:\n      - main\n", False),
    ("on:\n  push:\n    branches-ignore:\n      - 'sync-backup/**'\n", False),
    ("on: pull_request\n", False),
    ("name: no trigger\n", True),
])
def test_batch_c_workflow_rules(sb, on, starts):
    wt = local_c(sb)
    sb.commit(wt, ".github/workflows/ci.yml", "name: ci\n" + on + "jobs: {}\n", "ci")
    _, _, _, _, tsv = sb.classify()
    rc, so, se = sb.clean(tsv, "C", "--allow-publish")
    if starts:
        assert rc == 1 and os.path.isdir(wt) and "push would start CI: .github/workflows/ci.yml" in so, so
    else:
        assert rc == 0, so + se


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores directory permissions")
def test_first_fail_stops_the_batch_across_repos(tmp_path):
    a, b = Sandbox(tmp_path, "wsa"), Sandbox(tmp_path, "wsb")
    wa, wb = make(a, "anc"), make(b, "anc")
    _, _, _, _, ta = a.classify()
    lines_a = open(ta).read().splitlines()               # classify.tsv is shared: read it before B's run
    _, _, _, _, tb = b.classify()
    rows_b = open(tb).read().splitlines()[1:]
    assert len(lines_a) == 2 and len(rows_b) == 1 and lines_a[1] != rows_b[0]
    both = tmp_path / "both.tsv"
    both.write_text("\n".join(lines_a + rows_b) + "\n")
    parent = os.path.dirname(wa)
    os.chmod(parent, 0o555)                                # git cannot delete the folder: a FAIL
    try:
        rc, so, se = a.clean(str(both), "A", "--execute")
    finally:
        os.chmod(parent, 0o755)
    assert rc == 1, so + se
    assert "FAIL" in so and "STOPPED: 1 rows not processed" in so and wb in so
    assert "no longer registered, folder left with 0 entries (needs rmdir)" in so   # what the failed remove left
    assert os.path.isdir(wb)


# ---- round 2 ---------------------------------------------------------------------------------

def test_ignored_data_is_seen_even_when_config_hides_untracked_files(sb):
    sb.commit(sb.root, ".gitignore", "build/\n", "ignore")
    sb.git(sb.root, "push", "-q", "origin", "main")
    sb.git(sb.root, "config", "status.showUntrackedFiles", "no")      # shared by every worktree
    wt = make(sb, "anc")
    os.makedirs(os.path.join(wt, "build"))
    open(os.path.join(wt, "build", "out.bin"), "w").write("x\n")
    _, rows, _, _, tsv = sb.classify()
    assert rows["anc"]["ignored"] == "1"
    rc, so, se = sb.clean(tsv, "A", "--execute")
    assert rc == 1 and os.path.isdir(wt) and "ignored non-cache" in so


LINE_NAME = "sync-backup/local-tester-20260101"


def wf(on):
    return "name: ci\n" + on + "jobs: {}\n"


# (on: block, a problem with the line parser, a problem with PyYAML)
WORKFLOW_CASES = [
    ("on:\n  push:\n    branches: ['sync-*/**']\n", True, True),
    ("on:\n  push:\n    branches-ignore: ['sync-backup/manual-only']\n", True, True),
    ("on:\n  push:\n    branches-ignore: ['sync-backup/**']\n", False, False),
    ("on: [\n  push,\n  pull_request\n]\n", True, True),
    ("on:\n  push:\n    branches: ['main']\n", False, False),
    ("on:\n  push:\n    branches: ['**/*']\n", True, True),
    ("on:\n  push:\n    branches: ['!main']\n", True, True),
    ("on:\n  push:\n    branches: ['rel+']\n", True, True),
    ("on:\n  push:\n    branches: ['sync-backupp?/**']\n", True, True),
    ("on:\n  push:\n    branches: [\n      main\n    ]\n", True, False),
    ("on: {push: {branches: [main]}}\n", True, False),
    ("on:\n  push:\n    branches: ['sync-backup/**/*']\n", True, True),
    ("on:\n  push:\n    branches: ['**/x']\n", True, True),
    ("on:\n  push:\n    branches:\n      - >-\n        sync-backup/**\n", True, True),
    ("on:\n  push:\n    branches:\n      - main\n        continued\n", True, False),
    ("on:\n  push:\n    branches: &b [main]\n", True, False),
    ("on:\n  create:\n", True, True),
    ("on: pull_request\n", False, False),
    ("name: no trigger\n", True, True),
]


@pytest.mark.parametrize("mode", ["line", "yaml"])
@pytest.mark.parametrize("on,line_bad,yaml_bad", WORKFLOW_CASES)
def test_workflow_filters_are_decided_against_the_real_backup_name(monkeypatch, mode, on, line_bad, yaml_bad):
    if mode == "line":
        monkeypatch.setattr(cw, "_yaml", None)
    elif cw._yaml is None:
        pytest.skip("PyYAML not installed")
    assert bool(cw.workflow_problem(wf(on), LINE_NAME)) == (line_bad if mode == "line" else yaml_bad)


def test_workflow_yaml_reads_a_bare_on_key_as_true(monkeypatch):
    if cw._yaml is None:
        pytest.skip("PyYAML not installed")
    assert cw._yaml.safe_load("on: push\n") == {True: "push"}
    assert cw.workflow_problem("on: push\n", LINE_NAME)
    assert cw.workflow_problem('"on":\n  pull_request:\n', LINE_NAME) == ""


def test_batch_c_keeps_when_a_glob_filter_matches_the_backup_branch(sb):
    wt = local_c(sb)
    sb.commit(wt, ".github/workflows/ci.yml", wf("on:\n  push:\n    branches: ['sync-*/**']\n"), "ci")
    _, _, _, _, tsv = sb.classify()
    rc, so, se = sb.clean(tsv, "C", "--allow-publish")
    assert rc == 1 and os.path.isdir(wt) and "push would start CI" in so
    assert remote_sha(sb, LINE_NAME) == ""


def run_in_process(sb, monkeypatch, tsv, batch, *extra):
    for k, v in sb.env.items():
        if k.startswith("GIT_"):
            monkeypatch.setenv(k, v)
    return cw.main(["--tsv", tsv, "--batch", batch, "--log", os.path.join(sb.tmp, "clean.log"),
                    "--claude-dir", sb.claude, "--user", "tester", "--date", "20260101",
                    "--no-protect-list", *extra])


def test_batch_b_rechecks_after_the_lines_check(sb, monkeypatch, capsys):
    sb.commit(sb.root, ".gitignore", "*.out\n", "ignore")
    sb.git(sb.root, "push", "-q", "origin", "main")
    wt = make(sb, "squash")
    _, rows, _, _, tsv = sb.classify()
    assert rows["squash"]["verdict"] == "MERGED-lines-landed"
    real = cw.lib.run_lines_check

    def slow_check(*a, **k):
        out = real(*a, **k)
        open(os.path.join(wt, "late.out"), "w").write("only copy\n")
        return out
    monkeypatch.setattr(cw.lib, "run_lines_check", slow_check)
    rc = run_in_process(sb, monkeypatch, tsv, "B", "--execute")
    out = capsys.readouterr().out
    assert rc == 1 and os.path.isdir(wt) and "ignored non-cache" in out


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any folder")
def test_unreadable_transcript_folder_is_not_read_as_no_transcript(sb):
    wt = make(sb, "anc")
    _, rows, _, _, tsv = sb.classify()
    assert rows["anc"]["verdict"] == "MERGED-ancestor"
    before = os.path.join(sb.tmp, "before.tsv")
    shutil.copy(tsv, before)
    folder = os.path.dirname(sb.transcript(wt, 40 * 86400))
    os.chmod(folder, 0)
    try:
        assert sb.classify()[1]["anc"]["verdict"] == "UNKNOWN"
        rc, so, se = sb.clean(before, "A", "--execute")
        assert rc == 1 and os.path.isdir(wt) and "FAIL" in so
    finally:
        os.chmod(folder, 0o755)


def test_clean_prints_protect_list_warnings(sb, tmp_path):
    wt = make(sb, "anc")
    _, _, _, _, tsv = sb.classify()
    pf = tmp_path / "p.json"
    pf.write_text('[{"name": "s1", "alive": true}, "/somewhere/else"]')
    rc, so, se = sb.clean(tsv, "A", "--protect", str(pf))
    assert rc == 0 and "session 's1' has no cwd or worktree" in se


def test_remove_state_names_the_outcomes_and_never_claims_intact(sb):
    wt = make(sb, "anc")
    assert cw.remove_state(sb.root, wt) == "still registered; folder remains, integrity unknown"
    assert cw.remove_state(sb.root, wt + "-nope") == "folder gone"
    # A partial removal: still registered, but the files are gone.
    for name in os.listdir(wt):
        if name != ".git":
            os.remove(os.path.join(wt, name))
    assert cw.remove_state(sb.root, wt) == "still registered; folder emptied (1 entries left): check it before use"
    sb.git(sb.root, "worktree", "remove", "--force", wt)
    os.makedirs(wt)
    open(os.path.join(wt, "left.txt"), "w").write("x\n")
    assert cw.remove_state(sb.root, wt) == "no longer registered, folder left with 1 entries (needs rmdir)"


# ---- round 3 ---------------------------------------------------------------------------------

def after_nth_local_checks(monkeypatch, n, action):
    """Run action() right after the n-th local_checks call (1 = the first look, 2 = the recheck)."""
    real, calls = cw.local_checks, []

    def wrapped(*a, **k):
        r = real(*a, **k)
        calls.append(1)
        if len(calls) == n:
            action()
        return r
    monkeypatch.setattr(cw, "local_checks", wrapped)


def dirty_row(sb, tmp_path, name="d"):
    wt = sb.worktree(name, detach=True)
    sb.land_on_main("fix.txt", "the fix line\n")
    open(os.path.join(wt, "fix.txt"), "w").write("the fix line\n")
    _, rows, _, _, tsv = sb.classify()
    assert rows[name]["verdict"] == "DIRTY-review"
    ap = tmp_path / "approved.txt"
    ap.write_text(wt + "\n")
    return wt, tsv, str(ap)


def test_dirty_submodule_hidden_by_config_keeps_the_row(sb, tmp_path):
    src = os.path.join(sb.tmp, "sub-src.git")
    sb.git(sb.tmp, "init", "-q", "--bare", "-b", "main", src)
    work = os.path.join(sb.tmp, "sub-work")
    sb.git(sb.tmp, "clone", "-q", src, work)
    sb.commit(work, "s.txt", "sub line\n", "s")
    sb.git(work, "push", "-q", "origin", "main")
    sb.git(sb.root, "-c", "protocol.file.allow=always", "submodule", "add", "-q", src, "sm")
    sb.git(sb.root, "commit", "-q", "-m", "add the submodule")
    sb.git(sb.root, "push", "-q", "origin", "main")
    wt = sb.worktree("withsub", detach=True)
    sb.git(wt, "-c", "protocol.file.allow=always", "submodule", "update", "--init", "-q")
    open(os.path.join(wt, "sm", "extra.txt"), "w").write("uncommitted work\n")       # a dirty submodule
    sb.git(sb.root, "config", "submodule.sm.ignore", "all")                          # hides it from status
    sb.land_on_main("fix.txt", "the fix line\n")
    open(os.path.join(wt, "fix.txt"), "w").write("the fix line\n")
    _, rows, _, _, tsv = sb.classify()
    assert rows["withsub"]["verdict"] == "DIRTY-review"
    ap = tmp_path / "approved.txt"
    ap.write_text(wt + "\n")
    rc, so, se = sb.clean(tsv, "DIRTY", "--approved", str(ap))
    assert rc == 1 and os.path.isdir(wt) and os.path.exists(os.path.join(wt, "sm", "extra.txt")), so + se
    assert "sm" in so and "KEEP" in so


def test_dirty_proof_notices_a_change_made_after_an_earlier_proof(sb, tmp_path):
    wt, _, _ = dirty_row(sb, tmp_path)
    first = cw.dirty_proof(wt, "origin/main")
    assert cw.dirty_proof(wt, "origin/main") == first
    open(os.path.join(wt, "fix.txt"), "w").write("edited late\n")
    with pytest.raises(cw.Keep):
        cw.dirty_proof(wt, "origin/main")


def test_dirty_proof_notices_a_different_copy_staged_after_an_earlier_proof(sb, tmp_path):
    wt, _, _ = dirty_row(sb, tmp_path)
    cw.dirty_proof(wt, "origin/main")
    open(os.path.join(wt, "fix.txt"), "w").write("unique staged work\n")
    sb.git(wt, "add", "fix.txt")
    open(os.path.join(wt, "fix.txt"), "w").write("the fix line\n")
    with pytest.raises(cw.Keep, match="staged change"):
        cw.dirty_proof(wt, "origin/main")


def test_dirty_proof_notices_a_new_dirty_path_after_an_earlier_proof(sb, tmp_path):
    wt, _, _ = dirty_row(sb, tmp_path)
    cw.dirty_proof(wt, "origin/main")
    open(os.path.join(wt, "extra.txt"), "w").write("new\n")
    with pytest.raises(cw.Keep):
        cw.dirty_proof(wt, "origin/main")


@pytest.mark.parametrize("how", ["other-branch", "detached"])
def test_worktree_identity_is_read_again_for_every_item_and_before_the_remove(sb, monkeypatch, capsys, how):
    wt = make(sb, "squash")
    _, rows, _, _, tsv = sb.classify()
    assert rows["squash"]["verdict"] == "MERGED-lines-landed"
    switch = (["checkout", "-q", "-b", "other"] if how == "other-branch" else ["checkout", "-q", "--detach"])
    after_nth_local_checks(monkeypatch, 1, lambda: sb.git(wt, *switch))      # same SHA, new identity
    rc = run_in_process(sb, monkeypatch, tsv, "B", "--execute")
    out = capsys.readouterr().out
    assert rc == 1 and os.path.isdir(wt), out
    assert "branch changed since the classification" in out


# ---- round 4 ---------------------------------------------------------------------------------

def test_execute_is_refused_for_batches_c_and_dirty_and_changes_nothing(sb, tmp_path):
    c_wt = local_c(sb)
    sb.land_on_main("fix.txt", "the fix line\n")
    d_wt = sb.worktree("dirtyrow", detach=True)
    sb.git(d_wt, "checkout", "-q", "--detach", "HEAD~1")
    open(os.path.join(d_wt, "fix.txt"), "w").write("the fix line\n")
    _, rows, _, _, tsv = sb.classify()
    assert rows["local"]["verdict"] == "LOCAL-ONLY-work" and rows["dirtyrow"]["verdict"] == "DIRTY-review"
    ap = tmp_path / "approved.txt"
    ap.write_text(d_wt + "\n")
    for batch, extra in (("C", ()), ("C", ("--allow-publish",)), ("DIRTY", ("--approved", str(ap)))):
        rc, so, se = sb.clean(tsv, batch, "--execute", *extra)
        assert rc == 2 and so == "", (batch, so, se)
        assert "batch %s runs as a dry run only" % batch in se
    assert os.path.isdir(c_wt) and os.path.isdir(d_wt) and os.path.exists(os.path.join(d_wt, "fix.txt"))
    assert remote_sha(sb, LINE_NAME) == "" and "local" in branches(sb)
    assert not os.path.exists(os.path.join(sb.tmp, "clean.log"))          # nothing written, not even the log


def non_utf8_file(wt, stem=b"bad-"):
    path = os.path.join(os.fsencode(wt), stem + b"\xff\xfe.txt")
    try:
        with open(path, "wb") as fh:
            fh.write(b"x\n")
    except OSError:
        pytest.skip("this file system refuses a non-UTF-8 name")
    return path


def test_strict_git_refuses_output_with_a_name_that_is_not_utf8(sb):
    wt = make(sb, "anc")
    non_utf8_file(wt)
    with pytest.raises(cw.lib.GitError, match="not valid UTF-8"):
        cw.lib.git(wt, "status", "--porcelain", "-z", "--untracked-files=all", strict=True)
    assert "bad-" in cw.lib.git(wt, "status", "--porcelain", "-z", "--untracked-files=all")[1]    # not strict: read


def test_a_non_utf8_name_makes_the_row_unknown_and_keeps_it(sb):
    sb.git(sb.root, "config", "core.quotepath", "off")       # git then prints the raw bytes of a name
    wt = make(sb, "anc")
    _, rows, _, _, tsv = sb.classify()
    assert rows["anc"]["verdict"] == "MERGED-ancestor"
    before = os.path.join(sb.tmp, "before.tsv")
    shutil.copy(tsv, before)
    non_utf8_file(wt)
    _, rows, _, _, _ = sb.classify()
    assert rows["anc"]["verdict"] == "UNKNOWN" and "UTF-8" in rows["anc"]["note"]
    rc, so, se = sb.clean(before, "A", "--execute")
    assert rc == 1 and os.path.isdir(wt) and "REMOVED" not in so


def fake_bin(tmp_path, sub="fakebin", **scripts):
    d = tmp_path / sub
    d.mkdir()
    for name, body in scripts.items():
        f = d / name
        f.write_text("#!/bin/sh\n" + body + "\n")
        f.chmod(0o755)
    return str(d)


def test_a_failing_lsof_is_a_liveness_error_even_with_output(tmp_path, monkeypatch):
    fb = fake_bin(tmp_path, ps="echo '1 init'", lsof="printf 'p1\\nn/tmp\\n'; exit 1")
    monkeypatch.setenv("PATH", fb + os.pathsep + os.environ["PATH"])
    real_isdir = os.path.isdir
    monkeypatch.setattr(cw.lib.os.path, "isdir", lambda p: False if p == "/proc/self" else real_isdir(p))
    with pytest.raises(cw.lib.LivenessError, match="lsof"):
        cw.lib.process_table()
    fb2 = fake_bin(tmp_path, "okbin", ps="echo '1 init'", lsof="printf 'p1\\nn/tmp\\n'")
    monkeypatch.setenv("PATH", fb2 + os.pathsep + os.environ["PATH"])
    assert cw.lib.process_table() == [(1, "/tmp", "init")]            # a clean scan still works


def test_an_unreadable_proc_listing_is_a_liveness_error(monkeypatch):
    def boom(path):
        raise PermissionError("no")
    monkeypatch.setattr(cw.lib.os, "listdir", boom)
    with pytest.raises(cw.lib.LivenessError, match="/proc"):
        cw.lib.process_table()


# ---- round 5 ---------------------------------------------------------------------------------

def test_the_script_holds_no_code_that_pushes_or_force_removes():
    with open(os.path.join(SCRIPTS, "clean_worktrees.py"), encoding="utf-8") as fh:
        src = fh.read()
    for line in src.splitlines():                               # "push" is a YAML trigger name elsewhere
        assert not ("lib.git(" in line and '"push"' in line), line
    assert '"--force"' not in src and "'--force'" not in src and "REMOVED-FORCED" not in src
    assert cw.backup_check and not hasattr(cw, "backup")


# ---- round 6: batch A deletes a branch only with the right upstream; /proc cwd rule ------------

def batch_a_branch_line(sb, wt):
    _, rows, _, _, tsv = sb.classify()
    assert rows[os.path.basename(wt)]["verdict"] == "MERGED-ancestor"
    rc, so, se = sb.clean(tsv, "A", "--execute")
    return rc, so, [l for l in so.splitlines() if l.startswith("BRANCH-")]


def test_batch_a_deletes_a_branch_that_tracks_the_default_branch(sb):
    wt = make(sb, "anc", "tracksmain")
    rc, so, lines = batch_a_branch_line(sb, wt)
    assert rc == 0, so
    assert lines and lines[0].startswith("BRANCH-DELETED") and "tracksmain" not in branches(sb)
    assert not os.path.exists(wt)


def test_batch_a_deletes_a_branch_whose_upstream_is_gone(sb):
    wt = make(sb, "anc", "gonebranch")
    sb.push(wt, "gonebranch")                     # upstream becomes origin/gonebranch
    sb.delete_remote("gonebranch")                # ... and then vanishes: [gone]
    assert "gone" in sb.git(sb.root, "for-each-ref", "--format=%(upstream:track)", "refs/heads/gonebranch")
    rc, so, lines = batch_a_branch_line(sb, wt)
    assert rc == 0, so
    assert lines and lines[0].startswith("BRANCH-DELETED") and "gonebranch" not in branches(sb)


def test_batch_a_keeps_a_branch_with_no_upstream(sb):
    wt = sb.worktree("noupstream")                # --no-track: no upstream at all
    rc, so, lines = batch_a_branch_line(sb, wt)
    assert rc == 1, so
    assert lines and lines[0].startswith("BRANCH-KEPT") and "no upstream" in lines[0]
    assert not os.path.exists(wt) and "noupstream" in branches(sb)


def test_batch_a_keeps_a_branch_whose_upstream_is_a_live_topic_branch(sb):
    wt = sb.worktree("topic")
    sb.push(wt, "topic")                          # upstream origin/topic, still on origin
    rc, so, lines = batch_a_branch_line(sb, wt)
    assert rc == 1, so
    assert lines and lines[0].startswith("BRANCH-KEPT") and "origin/topic" in lines[0]
    assert not os.path.exists(wt) and "topic" in branches(sb)


def _b(text):
    return text if isinstance(text, bytes) else text.encode()


def fake_proc(monkeypatch, comm, uid, cmdline=b"python3\0job.py\0", parent=None, cmdline_after=None):
    """/proc holds one fake process 900 with an unreadable cwd, owned by uid, with the given comm.
    parent: None, or (uid, comm, cmdline) of its parent process 800.
    cmdline_after: what later reads of the cmdline return (bytes, or an exception to raise)."""
    reads = []
    real_open, real_listdir, real_readlink, real_stat = builtins.open, os.listdir, os.readlink, os.stat

    def listdir(path="."):
        return ["900"] if path == "/proc" else real_listdir(path)

    def fake_open(path, *a, **k):
        if path == "/proc/900/cmdline":
            reads.append(path)
            if len(reads) > 1 and cmdline_after is not None:
                if isinstance(cmdline_after, Exception):
                    raise cmdline_after
                return io.BytesIO(cmdline_after)
            return io.BytesIO(cmdline)
        if path == "/proc/900/comm":
            return io.BytesIO(_b(comm) + b"\n")
        if path == "/proc/900/stat":
            return io.BytesIO(b"900 (" + _b(comm) + b") S 800 900 900 0 -1 0 0 0\n")
        if parent and path == "/proc/800/comm":
            return io.BytesIO(_b(parent[1]) + b"\n")
        if parent and path == "/proc/800/cmdline":
            return io.BytesIO(parent[2])
        if path.startswith("/proc/800/"):
            raise FileNotFoundError(2, "No such file or directory")
        return real_open(path, *a, **k)

    def readlink(path, *a, **k):
        if path == "/proc/900/cwd":
            raise PermissionError(13, "Permission denied")
        return real_readlink(path, *a, **k)

    def stat(path, *a, **k):
        if path == "/proc/900":
            return type("St", (), {"st_uid": uid})()
        if path == "/proc/800":
            if not parent:
                raise FileNotFoundError(2, "No such file or directory")
            return type("St", (), {"st_uid": parent[0]})()
        return real_stat(path, *a, **k)
    monkeypatch.setattr(os, "listdir", listdir)
    monkeypatch.setattr(builtins, "open", fake_open)
    monkeypatch.setattr(os, "readlink", readlink)
    monkeypatch.setattr(os, "stat", stat)


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_own_process_with_an_unreadable_cwd_is_a_liveness_error(monkeypatch):
    fake_proc(monkeypatch, "python3", os.getuid())
    with pytest.raises(cw.lib.LivenessError, match="own process 900 .python3."):
        cw.lib.process_table()


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
@pytest.mark.parametrize("comm", ["systemd", "(sd-pam)"])
def test_the_user_session_manager_is_not_fatal_and_keeps_its_command_line(monkeypatch, comm):
    fake_proc(monkeypatch, comm, os.getuid())
    assert cw.lib.process_table() == [(900, "", "python3 job.py ")]


USER_MANAGER = (os.getuid(), "systemd", b"/usr/lib/systemd/systemd\0--user\0")


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_a_daemon_gpg_agent_is_not_fatal(monkeypatch):
    fake_proc(monkeypatch, "gpg-agent", os.getuid(), cmdline=b"/usr/bin/gpg-agent\0--daemon\0")
    assert cw.lib.process_table() == [(900, "", "/usr/bin/gpg-agent --daemon ")]


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_a_supervised_gpg_agent_under_our_user_manager_is_not_fatal(monkeypatch):
    # The Claude VM's shape (2026-12-01): /usr/bin/gpg-agent --supervised, parent systemd --user.
    fake_proc(monkeypatch, "gpg-agent", os.getuid(), cmdline=b"/usr/bin/gpg-agent\0--supervised\0",
              parent=USER_MANAGER)
    assert cw.lib.process_table() == [(900, "", "/usr/bin/gpg-agent --supervised ")]


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
@pytest.mark.parametrize("parent", [
    None,                                                              # parent unreadable or gone
    (os.getuid(), "bash", b"bash\0"),                                  # started by hand
    (0, "systemd", b"/sbin/init\0"),                                   # system manager, not ours
    (os.getuid(), "systemd", b"/usr/lib/systemd/systemd\0--system\0"),  # not a --user manager
], ids=["no-parent", "shell", "pid1", "not-user"])
def test_a_supervised_gpg_agent_not_under_our_user_manager_fails_closed(monkeypatch, parent):
    # Codex review of c9538865: --supervised runs in the foreground and keeps its start cwd.
    monkeypatch.setattr(cw.lib, "_cwd_after_retry", lambda pid: None)
    fake_proc(monkeypatch, "gpg-agent", os.getuid(), cmdline=b"gpg-agent\0--supervised\0", parent=parent)
    with pytest.raises(cw.lib.LivenessError, match="own process 900 .gpg-agent."):
        cw.lib.process_table()


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_a_daemon_gpg_agent_naming_a_worktree_still_protects_it(monkeypatch):
    # Codex review of f44f4652: an exempt agent's command line must still match the worktree.
    fake_proc(monkeypatch, "gpg-agent", os.getuid(),
              cmdline=b"gpg-agent\0--daemon\0--homedir\0/w/tree\0")
    table = cw.lib.process_table()
    assert cw.lib.processes_on("/w/tree", table) == [900]


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_a_foreground_gpg_agent_with_an_unreadable_cwd_fails_closed(monkeypatch):
    # Codex review of 71a32cfc: gpg-agent --server keeps the cwd it started in (maybe a worktree).
    monkeypatch.setattr(cw.lib, "_cwd_after_retry", lambda pid: None)
    fake_proc(monkeypatch, "gpg-agent", os.getuid(), cmdline=b"gpg-agent\0--server\0")
    with pytest.raises(cw.lib.LivenessError, match="own process 900 .gpg-agent."):
        cw.lib.process_table()


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_another_users_process_keeps_an_empty_cwd(monkeypatch):
    fake_proc(monkeypatch, "python3", os.getuid() + 1)
    assert cw.lib.process_table() == [(900, "", "python3 job.py ")]


# ---- main thread exited: /proc/<pid>/cwd reads ENOENT while worker threads live ----------------

def fake_proc_enoent(monkeypatch, exists, task_cwds, uid=None, comm="python3", states=None,
                     leader_cwd=None, cmdline=b"python3\0job.py\0", flags=0, name=b"py"):
    """Fake process 900 whose /proc/900/cwd is ENOENT. exists: does /proc/900 still exist.
    task_cwds: {tid: cwd or None}; None means that thread's cwd does not read.
    states: {tid: state letter} for /proc/900/task/<tid>/stat; a thread not listed is "S"."""
    states = states or {}
    uid = os.getuid() if uid is None else uid
    real_open, real_listdir, real_readlink = builtins.open, os.listdir, os.readlink
    real_stat, real_exists = os.stat, os.path.exists

    def listdir(path="."):
        if path == "/proc":
            return ["900"]
        if path == "/proc/900/task":
            return list(task_cwds)
        return real_listdir(path)

    def fake_open(path, *a, **k):
        if path == "/proc/900/cmdline":
            return io.BytesIO(cmdline)
        if path == "/proc/900/stat":
            return io.BytesIO(b"900 (" + name + b") S 2 0 0 0 -1 %d 0 0\n" % flags)
        if path == "/proc/900/comm":
            return io.BytesIO(_b(comm) + b"\n")
        for tid in task_cwds:
            if path == "/proc/900/task/%s/stat" % tid:
                return io.BytesIO(b"%s (" % tid.encode() + name
                                  + b") %s 1 900 900 0 -1\n" % states.get(tid, "S").encode())
        return real_open(path, *a, **k)

    def readlink(path, *a, **k):
        if path == "/proc/900/cwd":
            if leader_cwd is not None:
                return leader_cwd
            raise FileNotFoundError(2, "No such file or directory")
        for tid, cwd in task_cwds.items():
            if path == "/proc/900/task/%s/cwd" % tid:
                if cwd is None:
                    raise FileNotFoundError(2, "No such file or directory")
                return cwd
        return real_readlink(path, *a, **k)

    def stat(path, *a, **k):
        if path == "/proc/900":
            return type("St", (), {"st_uid": uid})()
        return real_stat(path, *a, **k)

    def path_exists(path):
        return exists if path == "/proc/900" else real_exists(path)
    monkeypatch.setattr(os, "listdir", listdir)
    monkeypatch.setattr(builtins, "open", fake_open)
    monkeypatch.setattr(os, "readlink", readlink)
    monkeypatch.setattr(os, "stat", stat)
    monkeypatch.setattr(os.path, "exists", path_exists)


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_main_thread_gone_uses_a_worker_thread_cwd(monkeypatch):
    fake_proc_enoent(monkeypatch, True, {"900": None, "901": "/work/tree"}, states={"900": "Z"})
    assert cw.lib.process_table() == [(900, "/work/tree", "python3 job.py ")]


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_main_thread_gone_and_no_thread_cwd_reads_is_a_liveness_error(monkeypatch):
    fake_proc_enoent(monkeypatch, True, {"900": None, "901": None})
    with pytest.raises(cw.lib.LivenessError, match="own process 900 .python3."):
        cw.lib.process_table()


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_a_process_that_really_ended_is_skipped(monkeypatch):
    fake_proc_enoent(monkeypatch, False, {"900": "/work/tree"})
    assert cw.lib.process_table() == []


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_a_zombie_with_no_cwd_is_skipped_not_fatal(monkeypatch):
    # An exited child awaiting wait() keeps /proc/<pid> but has no cwd and no threads.
    fake_proc_enoent(monkeypatch, True, {"900": None}, states={"900": "Z"})
    assert cw.lib.process_table() == []


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_zombie_leader_with_a_live_worker_keeps_the_worker_cwd(monkeypatch):
    fake_proc_enoent(monkeypatch, True, {"900": None, "901": "/w/tree"}, states={"900": "Z"})
    table = cw.lib.process_table()
    assert table == [(900, "/w/tree", "python3 job.py ")]
    assert cw.lib.processes_on("/w/tree", table) == [900]


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_zombie_leader_with_a_live_worker_whose_cwd_is_unreadable_is_a_liveness_error(monkeypatch):
    fake_proc_enoent(monkeypatch, True, {"900": None, "901": None}, states={"900": "Z"})
    with pytest.raises(cw.lib.LivenessError, match="own process 900 .python3."):
        cw.lib.process_table()


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_all_threads_zombie_is_skipped(monkeypatch):
    fake_proc_enoent(monkeypatch, True, {"900": None, "901": None}, states={"900": "Z", "901": "Z"})
    assert cw.lib.process_table() == []


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_every_live_thread_cwd_is_reported(monkeypatch):
    fake_proc_enoent(monkeypatch, True, {"900": None, "901": "/", "902": "/w/tree"}, states={"900": "Z"})
    table = cw.lib.process_table()
    assert sorted(c for _, c, _ in table) == ["/", "/w/tree"]
    assert cw.lib.processes_on("/w/tree", table) == [900]


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_a_worker_thread_elsewhere_is_seen_even_when_the_main_thread_cwd_reads(monkeypatch):
    fake_proc_enoent(monkeypatch, True, {"900": "/home", "901": "/w/tree"}, leader_cwd="/home")
    table = cw.lib.process_table()
    assert (900, "/home", "python3 job.py ") in table
    assert cw.lib.processes_on("/w/tree", table) == [900]


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_a_kernel_thread_is_skipped_not_a_liveness_error(monkeypatch):
    fake_proc_enoent(monkeypatch, True, {"900": None}, comm="kworker/0:1",
                     cmdline=b"", flags=cw.lib.PF_KTHREAD)
    assert cw.lib.process_table() == []


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_an_empty_cmdline_without_the_kernel_flag_still_fails_closed(monkeypatch):
    monkeypatch.setattr(cw.lib, "_cwd_after_retry", lambda pid: None)
    fake_proc_enoent(monkeypatch, True, {"900": None}, cmdline=b"", flags=0)
    with pytest.raises(cw.lib.LivenessError):
        cw.lib.process_table()


# ---- a process or thread name (comm) may hold any bytes, not only UTF-8 ----

@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_a_non_utf8_thread_name_does_not_crash_the_scan(monkeypatch):
    fake_proc_enoent(monkeypatch, True, {"900": None, "901": "/w/tree"}, states={"900": "Z"},
                     name=b"worker\xff")
    table = cw.lib.process_table()
    assert cw.lib.processes_on("/w/tree", table) == [900]


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_a_kernel_thread_with_a_non_utf8_name_is_still_skipped(monkeypatch):
    fake_proc_enoent(monkeypatch, True, {"900": None}, comm=b"kworker\xff", cmdline=b"",
                     flags=cw.lib.PF_KTHREAD, name=b"kworker\xff")
    assert cw.lib.process_table() == []


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_an_own_process_with_a_non_utf8_comm_fails_closed_not_with_a_crash(monkeypatch):
    fake_proc(monkeypatch, b"job\xff", os.getuid())
    monkeypatch.setattr(cw.lib, "_cwd_after_retry", lambda pid: None)
    with pytest.raises(cw.lib.LivenessError, match="own process 900"):
        cw.lib.process_table()


# ---- a helper that execs into the worker while _cwd_after_retry waits (Codex review of 9a04adbf) ----

@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_a_helper_that_execs_during_the_retry_is_matched_on_the_new_command_line(monkeypatch):
    monkeypatch.setattr(cw.lib, "_cwd_after_retry", lambda pid: "/")
    fake_proc(monkeypatch, "launcher", os.getuid(), cmdline=b"launcher\0",
              cmdline_after=b"python3\0worker.py\0/w/tree\0")
    table = cw.lib.process_table()
    assert table == [(900, "/", "python3 worker.py /w/tree ")]
    assert cw.lib.processes_on("/w/tree", table) == [900]


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_a_cmdline_that_cannot_be_read_again_after_the_retry_fails_closed(monkeypatch):
    monkeypatch.setattr(cw.lib, "_cwd_after_retry", lambda pid: "/")
    fake_proc(monkeypatch, "launcher", os.getuid(), cmdline=b"launcher\0",
              cmdline_after=PermissionError(13, "Permission denied"))
    with pytest.raises(cw.lib.LivenessError, match="cmdline again"):
        cw.lib.process_table()
