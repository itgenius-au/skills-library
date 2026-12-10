"""Tests for worktrees_sweep.py. They run against throwaway repos under a temp folder, never /home.

A test cannot set a ctime in the past, so every check runs with a clock 30 days ahead (judge's
`now`, or the script's hidden --now). "Recent activity" is then a file whose mtime is set in that
future.
"""
import importlib.util
import json
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc (Linux)")

SCRIPT = str(Path(__file__).resolve().parents[1] / "worktrees_sweep.py")
FUTURE = time.time() + 30 * 86400

_spec = importlib.util.spec_from_file_location("worktrees_sweep", SCRIPT)
wt_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(wt_mod)


def git(*args, cwd):
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "init.defaultBranch=main", *args]
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def touch_recent(path):
    """Give a path an mtime one day before the test clock: activity inside the idle window."""
    when = FUTURE - 86400
    os.utime(path, (when, when), follow_symlinks=False)


class Box:
    """A fake machine: home/alice/projects/repo with worktrees in repo/.claude/worktrees/."""

    def __init__(self, root):
        self.root = Path(root)
        self.logs = self.root / "logs"
        self.glob = str(self.root / "home" / "*" / "projects")
        remote = self.root / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(remote)], check=True)
        self.repo = self.root / "home" / "alice" / "projects" / "repo"
        self.repo.parent.mkdir(parents=True)
        subprocess.run(["git", "clone", "-q", str(remote), str(self.repo)], check=True, capture_output=True)
        (self.repo / "a.txt").write_text("one")
        (self.repo / ".gitignore").write_text(".venv/\nnode_modules/\nsecret.dat\n.claude/\n")
        git("add", "a.txt", ".gitignore", cwd=self.repo)
        git("commit", "-q", "-m", "one", cwd=self.repo)
        git("push", "-q", "-u", "origin", "main", cwd=self.repo)
        (self.repo / ".claude" / "worktrees").mkdir(parents=True)

    def worktree(self, name, branch=True):
        path = self.repo / ".claude" / "worktrees" / name
        args = ["worktree", "add", "-q"] + (["-b", name] if branch else ["--detach"]) + [str(path)]
        git(*args, cwd=self.repo)
        return path

    def gitdir(self, path):
        return Path((path / ".git").read_text().split(":", 1)[1].strip())

    def plan(self, verified=(), procs=False):
        texts = wt_mod.sweep.live_references() if procs else []
        pairs, odd = wt_mod.candidates(wt_mod.find_repos(self.glob))
        rows = wt_mod.build_plan(pairs, odd, set(verified), 7, FUTURE) if procs else (
            [wt_mod.judge(r, p, texts, set(verified), 7, FUTURE) for r, p in pairs]
            + [{"path": p, "action": "keep", "reason": why} for _, p, why in odd])
        return {Path(r["path"]).name: r for r in rows}

    def sweep(self, *extra):
        cmd = [sys.executable, "-I", SCRIPT, "--projects-glob", self.glob, "--log-dir", str(self.logs),
               "--now", str(FUTURE), *extra]
        return subprocess.run(cmd, cwd=self.root, capture_output=True, text=True, timeout=120)


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


def verdict(plan, name):
    return plan[name]["action"], plan[name]["reason"]


# ---------------------------------------------------------------- removed

def test_clean_pushed_idle_worktree_is_planned(box):
    box.worktree("wt1")
    assert verdict(box.plan(), "wt1") == ("remove", "idle, clean, pushed")


def test_execute_removes_it_and_keeps_the_branch(box):
    path = box.worktree("wt1")
    result = box.sweep("--execute", "--max-items", "5", "--max-gb", "1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not path.exists()
    assert git("branch", "--list", "wt1", cwd=box.repo).strip().endswith("wt1")
    assert str(path) not in git("worktree", "list", cwd=box.repo)
    manifests = list(box.logs.glob("*-worktrees.jsonl"))
    assert len(manifests) == 1
    lines = [json.loads(line) for line in manifests[0].read_text().splitlines()]
    assert lines[0]["plan"]["path"] == str(path)
    assert {"path": str(path), "result": "removed"}.items() <= lines[1].items()
    assert "summary" in lines[-1]


def test_dry_run_removes_nothing(box):
    path = box.worktree("wt1")
    result = box.sweep()
    assert result.returncode == 0, result.stderr
    assert "plan total: 1 worktrees" in result.stdout
    assert "dry run: nothing removed" in result.stdout
    assert path.exists() and not box.logs.exists()


def test_list_prints_json_rows(box):
    box.worktree("wt1")
    result = box.sweep("--list")
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    assert [r["action"] for r in rows] == ["remove"]
    assert "plan total" in result.stderr


def test_venv_churn_is_not_activity(box):
    path = box.worktree("wt1")
    venv = path / ".venv" / "lib"
    venv.mkdir(parents=True)
    (venv / "mod.py").write_text("x")
    touch_recent(venv / "mod.py")
    touch_recent(venv)
    touch_recent(path / ".venv")
    assert verdict(box.plan(), "wt1")[0] == "remove"


def test_expired_lock_is_unlocked_and_removed(box):
    path = box.worktree("wt1")
    git("worktree", "lock", "--reason", "session x: keep until 2020-01-02 03:04 UTC", str(path), cwd=box.repo)
    assert verdict(box.plan(), "wt1")[0] == "remove"
    result = box.sweep("--execute", "--max-items", "5", "--max-gb", "1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert not path.exists()


def test_unpushed_head_is_removed_when_verified(box):
    path = box.worktree("wt1")
    (path / "b.txt").write_text("two")
    git("add", "b.txt", cwd=path)
    git("commit", "-q", "-m", "two", cwd=path)
    head = git("rev-parse", "HEAD", cwd=path)
    assert verdict(box.plan(), "wt1") == ("keep", "HEAD has commits on no remote")
    assert verdict(box.plan(verified={head}), "wt1")[0] == "remove"


# ---------------------------------------------------------------- each gate keeps it

def test_unregistered_folder_is_kept(box):
    (box.repo / ".claude" / "worktrees" / "stray").mkdir()
    assert verdict(box.plan(), "stray") == ("keep", "not a registered linked worktree")


def test_symlink_to_a_worktree_is_kept(box):
    path = box.worktree("wt1")
    os.symlink(path, box.repo / ".claude" / "worktrees" / "link")
    assert verdict(box.plan(), "link")[0] == "keep"


def test_live_process_keeps_it(box):
    path = box.worktree("wt1")
    proc = subprocess.Popen(["sleep", "60"], cwd=path)
    try:
        assert verdict(box.plan(procs=True), "wt1") == ("keep", "live process reference")
    finally:
        proc.kill()
        proc.wait()


def test_recent_change_keeps_it(box):
    path = box.worktree("wt1")
    touch_recent(path / "a.txt")
    assert verdict(box.plan(), "wt1")[1].startswith("changed ")


def test_tracked_change_keeps_it(box):
    path = box.worktree("wt1")
    (path / "a.txt").write_text("edited")
    assert verdict(box.plan(), "wt1") == ("keep", "has changes or untracked files")


def test_untracked_file_keeps_it(box):
    path = box.worktree("wt1")
    (path / "new.txt").write_text("n")
    assert verdict(box.plan(), "wt1") == ("keep", "has changes or untracked files")


def test_ignored_file_outside_rebuildable_folders_keeps_it(box):
    path = box.worktree("wt1")
    (path / "secret.dat").write_text("data")
    assert verdict(box.plan(), "wt1")[1].startswith("ignored file outside rebuildable folders")


def test_an_ignored_file_named_like_a_rebuildable_folder_keeps_it(box):
    path = box.worktree("wt1")
    (path / "notes").mkdir()
    (path / "notes" / "build").write_text("local work")
    excludes = box.repo / ".git" / "info" / "exclude"
    excludes.write_text(excludes.read_text() + "notes/build\n" if excludes.exists() else "notes/build\n")
    assert verdict(box.plan(), "wt1") == ("keep", "ignored file outside rebuildable folders: notes/build")


def test_ignored_files_in_node_modules_do_not_keep_it(box):
    path = box.worktree("wt1")
    (path / "node_modules" / "x").mkdir(parents=True)
    (path / "node_modules" / "x" / "i.js").write_text("1")
    assert verdict(box.plan(), "wt1")[0] == "remove"


@pytest.mark.parametrize("key, value", [("filter.x.clean", "touch {marker}"), ("filter.x.process", "touch {marker}"),
                                        ("include.path", "/dev/null")])
def test_a_config_that_runs_a_program_keeps_it_and_runs_nothing(box, tmp_path, monkeypatch, key, value):
    path = box.worktree("wt1")
    marker = tmp_path / "ran"
    git("config", key, value.format(marker=marker), cwd=box.repo)
    (box.gitdir(path).parent.parent / "info").mkdir(exist_ok=True)
    (box.gitdir(path).parent.parent / "info" / "attributes").write_text("* filter=x\n")  # applies in the worktree
    os.utime(path / "a.txt")  # a stat change makes git status run the clean filter

    def status_must_not_run(*_args):
        raise AssertionError("git status ran on a worktree whose config runs a program")
    monkeypatch.setattr(wt_mod, "status_problem", status_must_not_run)
    assert verdict(box.plan(), "wt1")[1].startswith("its config runs a program")
    assert not marker.exists()


def test_core_worktree_pointing_elsewhere_keeps_it(box, tmp_path, monkeypatch):
    path = box.worktree("wt1")
    (path / "a.txt").write_text("unsaved edit")  # dirty here; the folder git would check instead is clean
    elsewhere = box.worktree("other")
    git("config", "extensions.worktreeConfig", "true", cwd=box.repo)
    git("config", "--worktree", "core.worktree", str(elsewhere), cwd=path)
    real = wt_mod.status_problem

    def status(where, owner):
        assert where != str(path), "git status ran on wt1"
        return real(where, owner)
    monkeypatch.setattr(wt_mod, "status_problem", status)
    assert verdict(box.plan(), "wt1") == ("keep", "its config points core.worktree elsewhere")


def test_submodules_keep_it_before_git_status(box, monkeypatch):
    path = box.worktree("wt1")
    (path / ".gitmodules").write_text('[submodule "s"]\n\tpath = s\n\turl = ./s\n')
    monkeypatch.setattr(wt_mod, "status_problem", lambda *_a: pytest.fail("git status ran"))
    assert verdict(box.plan(), "wt1") == ("keep", "has submodules")


def test_skip_worktree_flag_keeps_it(box):
    path = box.worktree("wt1")
    git("update-index", "--skip-worktree", "a.txt", cwd=path)
    assert verdict(box.plan(), "wt1")[1].startswith("a flag hides changes")


def test_unpushed_head_keeps_it(box):
    path = box.worktree("wt1", branch=False)
    (path / "b.txt").write_text("two")
    git("add", "b.txt", cwd=path)
    git("commit", "-q", "-m", "two", cwd=path)
    row = box.plan()["wt1"]
    assert (row["action"], row["reason"]) == ("keep", "HEAD has commits on no remote")
    assert row["remotes"]


@pytest.mark.parametrize("reason, expect", [
    ("keep until 2099-01-01 UTC", "locked until 2099-01-01"),
    ("keep until 2099-01-01 10:30 UTC", "locked until 2099-01-01 10:30"),
    ("in use by a session", "locked: in use by a session"),
    ("keep until 2020-01-01", "locked: keep until 2020-01-01"),  # no UTC: kept
    ("keep until 2020-02-30 UTC", "locked, keep-until time not a real date"),
    ("keep until 2020-01-01 UTC or keep until 2099-01-01 UTC", "locked: keep until"),
    ("keep until 2020-01-01 10:00 UTC-08:00", "locked: keep until"),  # an offset is not plain UTC
    ("keep until 2020-01-01 10:00 UTC+1", "locked: keep until"),
    ("keep until 2020-01-01 UTC; extended: keep until 2099-01-01 10:00 UTC+1", "locked: keep until"),
])
def test_locks_that_have_not_expired_keep_it(box, reason, expect):
    path = box.worktree("wt1")
    git("worktree", "lock", "--reason", reason, str(path), cwd=box.repo)
    assert verdict(box.plan(), "wt1")[1].startswith(expect)


def test_lock_without_reason_keeps_it(box):
    path = box.worktree("wt1")
    git("worktree", "lock", str(path), cwd=box.repo)
    assert verdict(box.plan(), "wt1") == ("keep", "locked: no reason")


def test_stash_on_its_branch_keeps_it(box):
    path = box.worktree("wt1")
    (path / "a.txt").write_text("edited")
    git("stash", cwd=path)
    assert verdict(box.plan(), "wt1")[1].startswith("a stash was made")


def test_named_stash_on_its_branch_keeps_it_after_the_branch_moves(box):
    path = box.worktree("wt1")
    (path / "a.txt").write_text("edited")
    git("stash", "push", "-m", "half done", cwd=path)
    (path / "b.txt").write_text("two")
    git("add", "b.txt", cwd=path)
    git("commit", "-q", "-m", "two", cwd=path)
    git("push", "-q", "origin", "wt1", cwd=path)
    assert verdict(box.plan(), "wt1") == ("keep", "a stash was made on its branch")


def test_admin_folder_mtime_is_not_activity_but_a_commit_is(box):
    path = box.worktree("wt1")
    touch_recent(box.gitdir(path))  # a lock file made and removed by another tool
    assert verdict(box.plan(), "wt1")[0] == "remove"
    touch_recent(box.gitdir(path) / "logs" / "HEAD")  # positive control: a recent commit or checkout
    assert verdict(box.plan(), "wt1")[1].startswith("changed ")


def fake_git(fail_on):
    real = wt_mod.sweep.git

    def run(args, cwd, owner, extra=()):
        if args[:2] == ["worktree", fail_on]:
            raise RuntimeError(f"git worktree {fail_on} rc=128: boom")
        return real(args, cwd, owner, extra)
    return run


def test_failed_remove_puts_the_expired_lock_back(box, monkeypatch):
    path = box.worktree("wt1")
    git("worktree", "lock", "--reason", "keep until 2020-01-02 UTC", str(path), cwd=box.repo)
    row = box.plan()["wt1"]
    monkeypatch.setattr(wt_mod.sweep, "git", fake_git("remove"))
    error = wt_mod.remove_worktree(row, wt_mod.owner_of(str(path)))
    assert "boom" in error and "lock was put back" in error
    assert (box.gitdir(path) / "locked").read_text().strip() == "keep until 2020-01-02 UTC"


def test_failed_unlock_is_a_failure_not_a_crash(box, monkeypatch):
    path = box.worktree("wt1")
    git("worktree", "lock", "--reason", "keep until 2020-01-02 UTC", str(path), cwd=box.repo)
    row = box.plan()["wt1"]
    monkeypatch.setattr(wt_mod.sweep, "git", fake_git("unlock"))
    error = wt_mod.remove_worktree(row, wt_mod.owner_of(str(path)))
    assert "boom" in error and path.exists() and "put back" not in error
    assert (box.gitdir(path) / "locked").read_text().strip() == "keep until 2020-01-02 UTC"


def test_signal_after_git_unlocked_still_puts_the_lock_back(box, monkeypatch):
    path = box.worktree("wt1")
    git("worktree", "lock", "--reason", "keep until 2020-01-02 UTC", str(path), cwd=box.repo)
    row = box.plan()["wt1"]
    real = wt_mod.sweep.git

    def run(args, cwd, owner, extra=()):
        out = real(args, cwd, owner, extra)
        if args[:2] == ["worktree", "unlock"]:
            raise KeyboardInterrupt("signal 15")  # git finished the unlock, then the signal landed
        return out
    monkeypatch.setattr(wt_mod.sweep, "git", run)
    with pytest.raises(KeyboardInterrupt, match="lock was put back"):
        wt_mod.remove_worktree(row, wt_mod.owner_of(str(path)))
    assert (box.gitdir(path) / "locked").read_text().strip() == "keep until 2020-01-02 UTC"


def test_a_lock_changed_after_the_check_is_not_unlocked(box):
    path = box.worktree("wt1")
    git("worktree", "lock", "--reason", "keep until 2020-01-02 UTC", str(path), cwd=box.repo)
    row = box.plan()["wt1"]
    (box.gitdir(path) / "locked").write_text("in use again\n")
    assert wt_mod.remove_worktree(row, wt_mod.owner_of(str(path))) == "kept: the lock changed since the check"
    assert path.exists() and (box.gitdir(path) / "locked").read_text() == "in use again\n"


def test_head_moved_during_the_final_check_keeps_it(box, monkeypatch):
    path = box.worktree("wt1", branch=False)
    monkeypatch.setattr(wt_mod, "clock", lambda: FUTURE)

    def recheck():
        git("commit", "-q", "--allow-empty", "-m", "late", cwd=path)  # lands between the checks and the remove
        return []
    row = wt_mod.judge(str(box.repo), str(path), [], set(), 7, FUTURE, recheck=recheck)
    assert (row["action"], row["reason"]) == ("keep", "HEAD moved during the check")


def test_interrupt_after_unlock_puts_the_lock_back(box, monkeypatch):
    path = box.worktree("wt1")
    git("worktree", "lock", "--reason", "keep until 2020-01-02 UTC", str(path), cwd=box.repo)
    row = box.plan()["wt1"]
    real = wt_mod.sweep.git

    def run(args, cwd, owner, extra=()):
        if args[:2] == ["worktree", "remove"]:
            raise KeyboardInterrupt("signal 15")
        return real(args, cwd, owner, extra)
    monkeypatch.setattr(wt_mod.sweep, "git", run)
    with pytest.raises(KeyboardInterrupt, match="lock was put back"):
        wt_mod.remove_worktree(row, wt_mod.owner_of(str(path)))
    assert (box.gitdir(path) / "locked").exists()


@pytest.mark.parametrize("marker", ["MERGE_HEAD", "rebase-merge", "sequencer", "BISECT_LOG"])
def test_operation_in_progress_keeps_it(box, marker):
    path = box.worktree("wt1")
    target = box.gitdir(path) / marker
    if marker.islower():
        target.mkdir()
    else:
        target.write_text(git("rev-parse", "HEAD", cwd=path) + "\n")
    assert verdict(box.plan(), "wt1") == ("keep", f"in progress: {marker}")


def test_one_worktree_kept_does_not_stop_the_others(box):
    box.worktree("wt1")
    dirty = box.worktree("wt2")
    (dirty / "new.txt").write_text("n")
    result = box.sweep("--execute", "--max-items", "5", "--max-gb", "1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert dirty.exists() and not (box.repo / ".claude" / "worktrees" / "wt1").exists()


# ---------------------------------------------------------------- limits and usage

def test_execute_needs_limits(box):
    box.worktree("wt1")
    assert box.sweep("--execute").returncode == 2


def test_over_the_limit_aborts_and_removes_nothing(box):
    path = box.worktree("wt1")
    box.worktree("wt2")
    result = box.sweep("--execute", "--max-items", "1", "--max-gb", "1")
    assert result.returncode == 1
    assert "ABORT" in result.stdout
    assert path.exists() and not box.logs.exists()


def test_bad_verified_heads_is_a_usage_error(box, tmp_path):
    heads = tmp_path / "heads.txt"
    heads.write_text("not-a-sha\n")
    assert box.sweep("--verified-heads", str(heads)).returncode == 2


def test_now_is_refused_with_the_real_glob():
    result = subprocess.run([sys.executable, "-I", SCRIPT, "--now", "1"], capture_output=True, text=True)
    assert result.returncode == 2 and "tests only" in result.stdout


# ---------------------------------------------------------------- GitHub step

def fake_gh(tmp_path, prs):
    """Put a `gh` on PATH that is signed in and answers `pr list` with prs."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    script = bindir / "gh"
    script.write_text("#!/bin/sh\n"
                      "if [ \"$1\" = auth ]; then exit 0; fi\n"
                      f"echo '{json.dumps(prs)}'\n")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"}


def plan_row(head):
    return {"path": "/x/.claude/worktrees/wt1", "action": "keep", "reason": "HEAD has commits on no remote",
            "branch": "refs/heads/wt1", "head": head, "remotes": ["https://github.com/example/repo.git"]}


@pytest.mark.parametrize("pr_head, safe", [("a" * 40, True), ("b" * 40, False)])
def test_github_check_trusts_only_a_merged_pr_with_the_exact_head(tmp_path, pr_head, safe):
    if os.geteuid() == 0:
        pytest.skip("--github-check refuses root")
    plan = tmp_path / "plan.jsonl"
    plan.write_text(json.dumps(plan_row("a" * 40)) + "\n")
    heads = tmp_path / "heads.txt"
    env = fake_gh(tmp_path, [{"number": 7, "headRefOid": pr_head}])
    result = subprocess.run([sys.executable, "-I", SCRIPT, "--github-check", str(plan), "--heads-out", str(heads)],
                            capture_output=True, text=True, env=env)
    assert result.returncode == 0, result.stdout + result.stderr
    assert heads.read_text() == ("a" * 40 + "\n" if safe else "")
    assert result.stdout.startswith("SAFE" if safe else "KEEP")


def test_github_check_aborts_when_gh_is_not_signed_in(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("--github-check refuses root")
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "gh").write_text("#!/bin/sh\necho 'not logged in' >&2\nexit 1\n")
    (bindir / "gh").chmod(0o755)
    plan = tmp_path / "plan.jsonl"
    plan.write_text(json.dumps(plan_row("a" * 40)) + "\n")
    result = subprocess.run([sys.executable, "-I", SCRIPT, "--github-check", str(plan), "--heads-out",
                             str(tmp_path / "h.txt")], capture_output=True, text=True,
                            env={**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"})
    assert result.returncode == 1 and not (tmp_path / "h.txt").exists()
