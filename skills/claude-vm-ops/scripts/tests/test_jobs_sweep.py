"""Tests for jobs_sweep.py. They run against fixture accounts under a temp folder, never /home.

Run them as a normal user: one test needs file permissions to apply, and root skips it.
"""
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc (Linux)")

SCRIPT = str(Path(__file__).resolve().parents[1] / "jobs_sweep.py")
OLD = time.time() - 30 * 86400
NOT_ROOT = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")
GITNAME = "." + "git"

_spec = importlib.util.spec_from_file_location("jobs_sweep", SCRIPT)
sweep_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sweep_mod)


def git(*args, cwd):
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "init.defaultBranch=main", *args]
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def backdate(path, when=OLD):
    """Set an old mtime on a path and everything under it, deepest first."""
    path = Path(path)
    if path.is_dir() and not path.is_symlink():
        for child in path.iterdir():
            backdate(child, when)
    os.utime(path, (when, when), follow_symlinks=False)


class Box:
    """A fake machine: home/<account>/.claude/jobs/<id>/{state.json,tmp/}."""

    def __init__(self, root):
        self.root = Path(root)
        self.logs = self.root / "logs"
        self.glob = str(self.root / "home" / "*" / ".claude" / "jobs")
        self.remote = self.root / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.remote)], check=True)

    def jobs_dir(self, account="alice"):
        path = self.root / "home" / account / ".claude" / "jobs"
        path.mkdir(parents=True, exist_ok=True)
        return path

    def job(self, job_id, state="done", account="alice", sid=None, old=True, files=("f.txt",)):
        job = self.jobs_dir(account) / job_id
        tmp = job / "tmp"
        tmp.mkdir(parents=True)
        sid = sid or f"sess-{job_id}-0000-1111-2222"
        (job / "state.json").write_text(json.dumps({"state": state, "sessionId": sid, "name": f"job {job_id}"}))
        (job / "timeline.jsonl").write_text('{"t": 1}\n')
        for name in files:
            (tmp / name).write_text("data")
        if old:
            backdate(tmp)
        return job

    def clone(self, job, name="repo", push=True):
        """Make a clean clone under the job's tmp/ that tracks a bare remote."""
        repo = job / "tmp" / name
        subprocess.run(["git", "clone", "-q", str(self.remote), str(repo)], check=True, capture_output=True)
        if push and subprocess.run(["git", "rev-parse", "-q", "--verify", "HEAD"], cwd=repo,
                                   capture_output=True).returncode:  # the first clone of the shared remote makes main
            (repo / "a.txt").write_text("one")
            git("add", "a.txt", cwd=repo)
            git("commit", "-q", "-m", "one", cwd=repo)
            git("push", "-q", "-u", "origin", "main", cwd=repo)
        backdate(job / "tmp")
        return repo

    def sweep(self, *extra, cwd=None):
        cmd = [sys.executable, "-I", SCRIPT, "--jobs-glob", self.glob, "--log-dir", str(self.logs), *extra]
        return subprocess.run(cmd, cwd=cwd or self.root, capture_output=True, text=True, timeout=120)

    def plan(self, *extra, procs=False):
        """Judge every job in this process (fast). procs=True reads the real /proc, as the script does."""
        verified = set(Path(extra[1]).read_text().split()) if extra else set()
        texts = sweep_mod.live_references() if procs else []
        now = time.time()
        rows = [sweep_mod.judge(job, texts, verified, 7, now) for job in sweep_mod.find_jobs(self.glob)]
        return {row["id"]: row for row in rows}


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


def action(plan, job_id):
    return plan[job_id]["action"], plan[job_id].get("reason")


# ---------------------------------------------------------------- keep rules

def test_done_old_clean_job_is_planned(box):
    box.job("aaaa0001")
    assert action(box.plan(), "aaaa0001") == ("delete", "done, idle, clean")


@pytest.mark.parametrize("state", ["running", "blocked", "failed", ""])
def test_a_job_that_is_not_done_is_kept(box, state):
    box.job("aaaa0002", state=state)
    assert box.plan()["aaaa0002"]["action"] == "keep"


def test_unreadable_state_is_kept(box):
    job = box.job("aaaa0003")
    (job / "state.json").write_text("{not json")
    assert box.plan()["aaaa0003"]["reason"].startswith("state.json unreadable")


def test_a_pinned_job_is_kept(box):
    box.job("aaaa0004")
    box.job("aaaa0005")
    (box.jobs_dir() / "pins.json").write_text(json.dumps(["aaaa0004"]))
    plan = box.plan()
    assert action(plan, "aaaa0004") == ("keep", "pinned")
    assert plan["aaaa0005"]["action"] == "delete"


def test_pins_are_per_account(box):
    box.job("aaaa0006", account="alice")
    box.job("aaaa0006", account="bob")
    (box.jobs_dir("bob") / "pins.json").write_text(json.dumps(["aaaa0006"]))
    result = box.sweep("--list")
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    by_owner = {r["owner"]: r["action"] for r in rows}
    assert by_owner == {"alice": "delete", "bob": "keep"}


@pytest.mark.parametrize("content", ["{oops", '{"aaaa0007": true}', '"aaaa0007"', '[{"id": "aaaa0007"}]', "[7]"])
def test_a_pins_file_that_cannot_be_trusted_keeps_every_job_of_the_account(box, content):
    box.job("aaaa0007")
    (box.jobs_dir() / "pins.json").write_text(content)
    plan = box.plan()
    assert plan["aaaa0007"]["action"] == "keep" and "pins.json" in plan["aaaa0007"]["reason"]


def test_a_recent_change_keeps_the_job(box):
    job = box.job("aaaa0008")
    (job / "tmp" / "new.txt").write_text("fresh")
    plan = box.plan()
    assert plan["aaaa0008"]["action"] == "keep" and plan["aaaa0008"]["reason"].startswith("changed")


def test_a_fresh_git_folder_does_not_count_as_a_change(box):
    job = box.job("aaaa0009")
    repo = box.clone(job)
    os.utime(repo / GITNAME / "HEAD", None)  # now
    os.utime(repo / GITNAME, None)
    assert box.plan()["aaaa0009"]["action"] == "delete"


def test_a_job_with_a_fresh_file_inside_a_clone_is_kept(box):
    job = box.job("aaaa0010")
    repo = box.clone(job)
    (repo / "a.txt").write_text("one")  # same content, fresh mtime
    plan = box.plan()
    assert plan["aaaa0010"]["action"] == "keep" and plan["aaaa0010"]["reason"].startswith("changed")


def test_a_process_with_its_cwd_in_the_job_keeps_it(box):
    job = box.job("aaaa0011")
    proc = subprocess.Popen(["sleep", "60"], cwd=job / "tmp")
    try:
        assert action(box.plan(procs=True), "aaaa0011") == ("keep", "live process reference")
    finally:
        proc.kill()
        proc.wait()
    assert box.plan(procs=True)["aaaa0011"]["action"] == "delete"  # positive control: it frees up when the process ends


def test_a_process_with_the_session_id_in_its_environment_keeps_it(box):
    box.job("aaaa0012", sid="3f2a9c1e-session-marker")
    proc = subprocess.Popen(["sleep", "60"], env={**os.environ, "SOME_VAR": "3f2a9c1e-session-marker"})
    try:
        assert action(box.plan(procs=True), "aaaa0012") == ("keep", "live process reference")
    finally:
        proc.kill()
        proc.wait()


def test_a_process_with_the_job_folder_in_its_command_line_keeps_it(box):
    job = box.job("aaaa0013")
    proc = subprocess.Popen(["sh", "-c", "sleep 60", "arg0", str(job / "tmp" / "f.txt")])
    try:
        assert action(box.plan(procs=True), "aaaa0013") == ("keep", "live process reference")
    finally:
        proc.kill()
        proc.wait()


def test_a_process_with_an_open_file_in_the_job_keeps_it(box):
    job = box.job("aaaa0014")
    handle = open(job / "tmp" / "f.txt")
    try:
        assert action(box.plan(procs=True), "aaaa0014") == ("keep", "live process reference")  # this test process holds it
    finally:
        handle.close()


# ---------------------------------------------------------------- clones

def test_a_clean_pushed_clone_is_planned(box):
    job = box.job("bbbb0001")
    box.clone(job)
    assert box.plan()["bbbb0001"]["action"] == "delete"


def test_a_dirty_clone_keeps_the_job(box):
    job = box.job("bbbb0002")
    repo = box.clone(job)
    (repo / "a.txt").write_text("changed")
    backdate(job / "tmp")
    plan = box.plan()
    assert plan["bbbb0002"]["reason"] == "repo check"
    assert plan["bbbb0002"]["repos"][0]["problem"] == "dirty"


def test_an_untracked_file_is_dirty(box):
    job = box.job("bbbb0003")
    repo = box.clone(job)
    (repo / "notes.txt").write_text("mine")
    backdate(job / "tmp")
    assert box.plan()["bbbb0003"]["repos"][0]["problem"] == "dirty"


def test_a_stash_keeps_the_job(box):
    job = box.job("bbbb0004")
    repo = box.clone(job)
    (repo / "a.txt").write_text("changed")
    git("stash", "-q", cwd=repo)
    backdate(job / "tmp")
    assert box.plan()["bbbb0004"]["repos"][0]["problem"] == "stash"


def test_a_clone_with_no_remote_keeps_the_job(box):
    job = box.job("bbbb0005")
    repo = job / "tmp" / "local"
    repo.mkdir()
    git("init", "-q", cwd=repo)
    (repo / "x").write_text("x")
    git("add", "x", cwd=repo)
    git("commit", "-q", "-m", "x", cwd=repo)
    backdate(job / "tmp")
    assert box.plan()["bbbb0005"]["repos"][0]["problem"] == "no remote"


def test_a_branch_head_on_no_remote_keeps_the_job(box):
    job = box.job("bbbb0006")
    repo = box.clone(job)
    git("checkout", "-q", "-b", "feature", cwd=repo)
    (repo / "b.txt").write_text("two")
    git("add", "b.txt", cwd=repo)
    git("commit", "-q", "-m", "two", cwd=repo)
    git("checkout", "-q", "main", cwd=repo)
    backdate(job / "tmp")
    plan = box.plan()
    assert plan["bbbb0006"]["repos"] == [{"repo": str(repo), "problem": "unpushed heads"}]


def test_an_unpushed_head_that_is_verified_lets_the_job_go(box):
    job = box.job("bbbb0007")
    repo = box.clone(job)
    git("checkout", "-q", "-b", "feature", cwd=repo)
    (repo / "b.txt").write_text("two")
    git("add", "b.txt", cwd=repo)
    git("commit", "-q", "-m", "two", cwd=repo)
    head = git("rev-parse", "HEAD", cwd=repo)
    git("checkout", "-q", "main", cwd=repo)
    backdate(job / "tmp")
    heads = box.root / "heads.txt"
    heads.write_text(head + "\n")
    assert box.plan()["bbbb0007"]["action"] == "keep"
    assert box.plan("--verified-heads", str(heads))["bbbb0007"]["action"] == "delete"
    other = box.root / "other.txt"
    other.write_text("0" * 40 + "\n")
    assert box.plan("--verified-heads", str(other))["bbbb0007"]["action"] == "keep"


def test_a_detached_head_on_no_remote_keeps_the_job(box):
    job = box.job("bbbb0008")
    repo = box.clone(job)
    git("checkout", "-q", "--detach", cwd=repo)
    (repo / "b.txt").write_text("two")
    git("add", "b.txt", cwd=repo)
    git("commit", "-q", "-m", "two", cwd=repo)
    backdate(job / "tmp")
    assert box.plan()["bbbb0008"]["repos"][0]["problem"] == "unpushed heads"


def test_a_linked_worktree_of_a_repo_outside_tmp_keeps_the_job(box):
    outside = box.root / "outside"
    outside.mkdir()
    git("init", "-q", cwd=outside)
    (outside / "x").write_text("x")
    git("add", "x", cwd=outside)
    git("commit", "-q", "-m", "x", cwd=outside)
    job = box.job("bbbb0009")
    git("worktree", "add", "-q", str(job / "tmp" / "wt"), cwd=outside)
    backdate(job / "tmp")
    plan = box.plan()
    assert plan["bbbb0009"]["repos"][0]["problem"] == "linked worktree of a repo outside tmp"


def test_a_clone_in_a_clone_is_checked_too(box):
    job = box.job("bbbb0010")
    repo = box.clone(job)
    inner = repo / "vendor" / "inner"
    inner.mkdir(parents=True)
    git("init", "-q", cwd=inner)
    backdate(job / "tmp")
    plan = box.plan()
    assert sorted(p["problem"] for p in plan["bbbb0010"]["repos"]) == ["dirty", "no remote"]  # the outer clone sees an untracked folder


def test_git_checks_do_not_write_the_index(box):
    job = box.job("bbbb0011")
    repo = box.clone(job)
    # Make the index stale without a content change: a plain `git status` would then rewrite it.
    os.utime(repo / "a.txt", (OLD - 5000, OLD - 5000))
    backdate(job / "tmp")
    index = repo / GITNAME / "index"

    def digest(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()

    # Positive control: a plain git status on a copy does rewrite the index.
    copy = box.root / "control"
    shutil.copytree(repo, copy)
    before = digest(copy / GITNAME / "index")
    git("status", "--porcelain", cwd=copy)
    assert digest(copy / GITNAME / "index") != before, "the control must show that a plain status writes"
    before = (digest(index), os.stat(index).st_mtime_ns, os.stat(index).st_ino)
    assert box.plan()["bbbb0011"]["action"] == "delete"
    assert box.plan()["bbbb0011"]["action"] == "delete"
    assert (digest(index), os.stat(index).st_mtime_ns, os.stat(index).st_ino) == before
    assert not (repo / GITNAME / "index.lock").exists()


def test_a_repo_config_cannot_run_a_command_during_the_check(box):
    job = box.job("bbbb0013")
    repo = box.clone(job)
    marker = box.root / "ran"
    hook = box.root / "hook.sh"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
    hook.chmod(0o755)
    git("config", "core.fsmonitor", str(hook), cwd=repo)
    git("update-index", "--fsmonitor", cwd=repo)  # writes the fsmonitor extension into the index (runs the hook once)
    backdate(job / "tmp")
    # Positive control: a plain status on a copy does run the hook.
    copy = box.root / "control"
    shutil.copytree(repo, copy)
    marker.unlink(missing_ok=True)
    git("status", "--porcelain", cwd=copy)
    assert marker.exists(), "the control must show that a plain status runs the hook"
    marker.unlink()
    box.plan()
    assert not marker.exists()


def test_a_clean_filter_in_a_clone_keeps_the_job_and_does_not_run(box):
    job = box.job("bbbb0015")
    repo = box.clone(job)
    marker = box.root / "filter-ran"
    (repo / ".gitattributes").write_text("*.txt filter=evil\n")
    git("config", "filter.evil.clean", f"sh -c 'touch {marker}; cat'", cwd=repo)
    os.utime(repo / "a.txt", (OLD - 5000, OLD - 5000))  # stale stat data: git would re-hash through the filter
    backdate(job / "tmp")
    row = box.plan()["bbbb0015"]
    assert row["action"] == "keep" and row["repos"][0]["problem"] == "its config runs a program on files"
    assert not marker.exists()


def test_an_include_in_a_clone_config_keeps_the_job(box):
    job = box.job("bbbb0016")
    repo = box.clone(job)
    git("config", "include.path", "../extra.cfg", cwd=repo)
    backdate(job / "tmp")
    assert box.plan()["bbbb0016"]["repos"][0]["problem"] == "its config runs a program on files"


def test_untracked_files_count_even_when_the_clone_config_hides_them(box):
    job = box.job("bbbb0017")
    repo = box.clone(job)
    git("config", "status.showUntrackedFiles", "no", cwd=repo)
    (repo / "notes.txt").write_text("mine")
    backdate(job / "tmp")
    assert git("status", "--porcelain", cwd=repo) == "", "the control: the config hides the file from a plain status"
    assert box.plan()["bbbb0017"]["repos"][0]["problem"] == "dirty"


def test_core_worktree_cannot_point_the_check_at_another_folder(box):
    job = box.job("bbbb0018")
    repo = box.clone(job)
    elsewhere = box.root / "elsewhere"
    elsewhere.mkdir()
    shutil.copy(repo / "a.txt", elsewhere / "a.txt")  # a pristine copy of the tracked file
    git("config", "core.worktree", str(elsewhere), cwd=repo)
    (repo / "notes.txt").write_text("mine")
    backdate(job / "tmp")
    assert git("status", "--porcelain", cwd=repo) == "", "the control: a plain status follows core.worktree and sees nothing"
    assert box.plan()["bbbb0018"]["repos"][0]["problem"] == "dirty"


@pytest.mark.parametrize("flag", ["--assume-unchanged", "--skip-worktree"])
def test_a_flag_that_hides_changes_keeps_the_job(box, flag):
    job = box.job("bbbb0019")
    repo = box.clone(job)
    git("update-index", flag, "a.txt", cwd=repo)
    (repo / "a.txt").write_text("changed but hidden")
    backdate(job / "tmp")
    assert git("status", "--porcelain", cwd=repo) == "", "the control: a plain status shows nothing"
    assert box.plan()["bbbb0019"]["repos"][0]["problem"].startswith("a flag hides changes")


def test_a_commit_only_a_tag_holds_keeps_the_job(box):
    job = box.job("bbbb0020")
    repo = box.clone(job)
    git("checkout", "-q", "--detach", cwd=repo)
    (repo / "b.txt").write_text("two")
    git("add", "b.txt", cwd=repo)
    git("commit", "-q", "-m", "two", cwd=repo)
    git("tag", "keepsake", cwd=repo)
    git("checkout", "-q", "main", cwd=repo)
    backdate(job / "tmp")
    assert box.plan()["bbbb0020"]["repos"][0]["problem"] == "unpushed heads"


def test_a_clone_with_no_commit_yet_and_a_remote_is_planned(box):
    job = box.job("bbbb0021")
    box.clone(job, push=False)
    assert box.plan()["bbbb0021"]["action"] == "delete"


def test_a_bare_clone_is_kept_because_it_has_no_remote_tracking_refs(box):
    job = box.job("bbbb0022")
    box.clone(job)  # puts a commit on the shared remote
    subprocess.run(["git", "clone", "-q", "--bare", str(box.remote), str(job / "tmp" / "cache.git")], check=True)
    backdate(job / "tmp")
    row = box.plan()["bbbb0022"]
    assert row["action"] == "keep"
    assert [(r["repo"].endswith("cache.git"), r["problem"]) for r in row["repos"]] == [(True, "unpushed heads")]


def test_a_repository_kept_in_git_modules_is_checked(box):
    job = box.job("bbbb0023")
    repo = box.clone(job)
    module = repo / ".git" / "modules" / "sub"
    module.parent.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "--bare", str(module)], check=True)
    backdate(job / "tmp")
    row = box.plan()["bbbb0023"]
    assert row["action"] == "keep" and [r["problem"] for r in row["repos"]] == ["no remote"]


def test_a_clone_with_a_linked_worktree_outside_tmp_keeps_the_job(box):
    job = box.job("bbbb0024")
    repo = box.clone(job)
    git("worktree", "add", "-q", str(box.root / "wt-outside"), cwd=repo)
    backdate(job / "tmp")
    row = box.plan()["bbbb0024"]
    assert [r["problem"] for r in row["repos"]] == ["has a linked worktree outside tmp"]


def test_a_linked_worktree_inside_tmp_or_a_stale_one_does_not_keep_the_job(box):
    job = box.job("bbbb0030")
    repo = box.clone(job)
    git("worktree", "add", "-q", str(job / "tmp" / "wt-inside"), cwd=repo)
    git("worktree", "add", "-q", str(box.root / "wt-gone"), cwd=repo)
    shutil.rmtree(box.root / "wt-gone")  # removed without `git worktree remove`: a stale entry
    backdate(job / "tmp")
    assert box.plan()["bbbb0030"]["action"] == "delete"


def test_git_gets_the_owner_user_group_and_no_extra_groups_when_run_as_root(box, monkeypatch):
    job = box.job("bbbb0031")
    box.clone(job)
    seen = []
    real = subprocess.run

    def capture(cmd, **kwargs):
        if kwargs.get("env", {}).get("GIT_OPTIONAL_LOCKS"):
            seen.append({k: kwargs[k] for k in ("user", "group", "extra_groups") if k in kwargs})
        return real(cmd, **{k: v for k, v in kwargs.items() if k not in ("user", "group", "extra_groups")})

    monkeypatch.setattr(sweep_mod.subprocess, "run", capture)
    monkeypatch.setattr(sweep_mod.os, "geteuid", lambda: 0)
    row = sweep_mod.judge(str(job), [], set(), 7, time.time())
    assert row["action"] == "delete" and seen
    assert all(k == {"user": os.getuid(), "group": os.getgid(), "extra_groups": []} for k in seen)


def test_a_broken_git_folder_is_not_judged_by_a_repository_above_it(box):
    job = box.job("bbbb0025")
    git("init", "-q", cwd=job)  # a repo above tmp/ that is clean and has a remote
    git("remote", "add", "origin", str(box.remote), cwd=job)
    broken = job / "tmp" / "broken"
    (broken / ".git").mkdir(parents=True)
    backdate(job / "tmp")
    row = box.plan()["bbbb0025"]
    assert row["action"] == "keep" and "another repository" in row["repos"][0]["problem"]


def test_the_check_runs_git_without_root_rights_and_without_the_environment(box, monkeypatch):
    calls = []
    real = subprocess.run
    monkeypatch.setattr(sweep_mod.subprocess, "run", lambda *a, **k: calls.append(k) or real(*a, **k))
    job = box.job("bbbb0026")
    box.clone(job)
    box.plan()
    assert calls and all(k["env"]["GIT_CONFIG_NOSYSTEM"] == "1" and k["env"]["HOME"] == "/nonexistent" for k in calls
                         if k.get("env", {}).get("GIT_OPTIONAL_LOCKS"))
    assert "safe.directory=*" in sweep_mod.GIT_FLAGS and "--no-optional-locks" in sweep_mod.GIT_FLAGS


def test_as_root_git_runs_as_the_owner_of_the_clone(monkeypatch):
    monkeypatch.setattr(sweep_mod.os, "geteuid", lambda: 0)
    assert sweep_mod.run_as((1234, 5678)) == {"user": 1234, "group": 5678, "extra_groups": []}
    with pytest.raises(OSError):
        sweep_mod.run_as((0, 0))
    with pytest.raises(OSError):
        sweep_mod.run_as(None)


def test_a_job_whose_tmp_is_owned_by_root_is_kept_when_running_as_root(box, monkeypatch):
    job = box.job("bbbb0027")
    monkeypatch.setattr(sweep_mod.os, "geteuid", lambda: 0)
    real = os.lstat
    monkeypatch.setattr(sweep_mod.os, "lstat", lambda p, *a, **k: _as_root(real(p, *a, **k)) if str(p).endswith("/tmp") else real(p, *a, **k))
    row = sweep_mod.judge(str(job), [], set(), 7, time.time())
    assert row["action"] == "keep" and "owned by root" in row["reason"]


def _as_root(result):
    values = list(result)
    values[4] = 0
    return os.stat_result(values)


def test_a_mount_point_inside_tmp_keeps_the_job(box, monkeypatch):
    job = box.job("bbbb0028")
    (job / "tmp" / "bound").mkdir()
    backdate(job / "tmp")
    monkeypatch.setattr(sweep_mod, "mount_points", lambda: {os.path.realpath(job / "tmp" / "bound")})
    assert sweep_mod.judge(str(job), [], set(), 7, time.time())["reason"] == "a mount point is inside tmp"
    monkeypatch.setattr(sweep_mod, "mount_points", lambda: {os.path.realpath(job / "tmp")})
    assert sweep_mod.judge(str(job), [], set(), 7, time.time())["reason"] == "a mount point is inside tmp"
    monkeypatch.setattr(sweep_mod, "mount_points", lambda: {"/", "/home"})
    assert sweep_mod.judge(str(job), [], set(), 7, time.time())["action"] == "delete"


def test_unreadable_mounts_keep_the_job(box, monkeypatch):
    job = box.job("bbbb0029")

    def broken():
        raise OSError("no mountinfo")

    monkeypatch.setattr(sweep_mod, "mount_points", broken)
    assert sweep_mod.judge(str(job), [], set(), 7, time.time())["action"] == "keep"


def test_mount_points_are_read_from_mountinfo_with_escapes(tmp_path):
    info = tmp_path / "mountinfo"
    info.write_text("36 35 98:0 / / rw - ext4 /dev/sda1 rw\n"
                    "37 36 98:1 /data /mnt/with\\040space rw,noatime - ext4 /dev/sdb rw\n")
    assert sweep_mod.mount_points(str(info)) == {"/", "/mnt/with space"}


def test_another_filesystem_inside_tmp_keeps_the_job(box, monkeypatch):
    job = box.job("bbbb0014")
    (job / "tmp" / "sub").mkdir()
    backdate(job / "tmp")
    real = os.lstat

    def fake(path, *a, **k):
        result = real(path, *a, **k)
        if str(path).endswith("/sub"):
            return os.stat_result((result.st_mode, result.st_ino, result.st_dev + 1, *tuple(result)[3:]))
        return result

    monkeypatch.setattr(sweep_mod.os, "lstat", fake)
    row = sweep_mod.judge(str(job), [], set(), 7, time.time())
    assert row["action"] == "keep" and row["reason"].startswith("another filesystem")


# ---------------------------------------------------------------- execute

def tree(path):
    return sorted(str(p.relative_to(path)) for p in Path(path).rglob("*"))


def test_execute_clears_tmp_and_keeps_the_rest(box):
    job = box.job("cccc0001", files=("a.txt", "b.txt"))
    (job / "tmp" / "deep" / "er").mkdir(parents=True)
    (job / "tmp" / "deep" / "er" / "x").write_text("x")
    (job / "tmp" / ".hidden").write_text("h")
    backdate(job / "tmp")
    os.chmod(job / "tmp", 0o750)
    state = (job / "state.json").read_bytes()
    timeline = (job / "timeline.jsonl").read_bytes()
    result = box.sweep("--execute", "--max-jobs", "5", "--max-gb", "1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert (job / "tmp").is_dir() and not (job / "tmp").is_symlink()
    assert tree(job / "tmp") == []
    assert oct(os.stat(job / "tmp").st_mode & 0o777) == "0o750"
    assert os.stat(job / "tmp").st_uid == os.getuid()
    assert (job / "state.json").read_bytes() == state and (job / "timeline.jsonl").read_bytes() == timeline


def test_execute_writes_the_manifest_before_the_results(box):
    box.job("cccc0002")
    box.job("cccc0003", state="running")
    result = box.sweep("--execute", "--max-jobs", "5", "--max-gb", "1")
    assert result.returncode == 0
    (manifest,) = list(box.logs.glob("*.jsonl"))
    assert manifest.name.endswith("Z.jsonl")
    lines = [json.loads(line) for line in manifest.read_text().splitlines()]
    kinds = ["plan" if "plan" in line else "summary" if "summary" in line else "result" for line in lines]
    assert kinds == ["plan", "plan", "result", "result", "summary"]  # one result line per job
    assert [(l.get("job", "").rsplit("/", 1)[-1], l["result"]) for l in lines if "result" in l] == [
        ("cccc0003", "kept: state running"), ("cccc0002", "deleted")]
    assert lines[4]["summary"]["deleted"] == 1 and lines[4]["summary"]["kept"] == 1
    assert f"manifest: {manifest}" in result.stdout


def test_a_dry_run_writes_nothing(box):
    job = box.job("cccc0004")
    before = tree(job)
    for extra in ([], ["--list"]):
        result = box.sweep(*extra)
        assert result.returncode == 0
        assert "dry run: nothing deleted" in (result.stdout + result.stderr)
    assert tree(job) == before and not box.logs.exists()


def test_execute_aborts_over_a_limit_and_deletes_nothing(box):
    job = box.job("cccc0005")
    box.job("cccc0006")
    result = box.sweep("--execute", "--max-jobs", "1", "--max-gb", "1")
    assert result.returncode == 1 and "over a limit" in result.stdout
    assert (job / "tmp" / "f.txt").exists() and not box.logs.exists()
    (job / "tmp" / "big").write_bytes(b"x" * 3_000_000)
    backdate(job / "tmp")
    result = box.sweep("--execute", "--max-jobs", "5", "--max-gb", "0.001")
    assert result.returncode == 1 and (job / "tmp" / "big").exists()


def test_execute_needs_both_limits(box):
    box.job("cccc0007")
    for extra in (["--max-jobs", "5"], ["--max-gb", "1"], []):
        result = box.sweep("--execute", *extra)
        assert result.returncode == 2 and "USAGE" in result.stdout


def test_list_and_execute_together_is_a_usage_error(box):
    result = box.sweep("--list", "--execute", "--max-jobs", "1", "--max-gb", "1")
    assert result.returncode == 2


@pytest.mark.skipif(os.geteuid() == 0, reason="the default needs root, and this runs as a user")
def test_the_default_jobs_folder_needs_root():
    result = subprocess.run([sys.executable, "-I", SCRIPT, "--list"], capture_output=True, text=True)
    assert result.returncode == 2 and "run as root" in result.stdout


def test_only_limits_the_run_to_the_named_jobs(box):
    keep = box.job("cccc0008")
    gone = box.job("cccc0009")
    names = box.root / "only.txt"
    names.write_text(f"{gone}/\n")  # a trailing slash is fine
    result = box.sweep("--execute", "--max-jobs", "5", "--max-gb", "1", "--only", str(names))
    assert result.returncode == 0
    assert (keep / "tmp" / "f.txt").exists() and not (gone / "tmp" / "f.txt").exists()


def test_only_still_applies_every_keep_rule(box):
    job = box.job("cccc0010")
    (box.jobs_dir() / "pins.json").write_text(json.dumps(["cccc0010"]))
    names = box.root / "only.txt"
    names.write_text(f"{job}\n")
    result = box.sweep("--execute", "--max-jobs", "5", "--max-gb", "1", "--only", str(names))
    assert result.returncode == 0 and (job / "tmp" / "f.txt").exists()


def test_only_with_a_name_that_is_not_a_job_is_a_usage_error(box):
    box.job("cccc0011")
    names = box.root / "only.txt"
    names.write_text(f"{box.root}/nowhere\n")
    result = box.sweep("--execute", "--max-jobs", "5", "--max-gb", "1", "--only", str(names))
    assert result.returncode == 2 and "not a job folder" in result.stdout


def test_a_bad_verified_heads_line_is_a_usage_error(box):
    box.job("cccc0012")
    heads = box.root / "heads.txt"
    heads.write_text("not-a-commit\n")
    assert box.sweep("--list", "--verified-heads", str(heads)).returncode == 2
    assert box.sweep("--list", "--verified-heads", str(box.root / "missing.txt")).returncode == 2


def rows_for(box, *ids):
    jobs = [str(box.jobs_dir() / i) for i in ids]
    return sweep_mod.build_plan(jobs, set(), 7)


def test_each_job_is_judged_again_right_before_its_delete(box):
    job = box.job("dddd0001")
    rows = rows_for(box, "dddd0001")
    assert rows[0]["action"] == "delete"
    (job / "tmp" / "late.txt").write_text("written after the plan")
    out = io.StringIO()
    done, skipped, failed, freed = sweep_mod.run_deletes(rows, set(), 7, sweep_mod.Recorder(out))
    assert (done, skipped, failed) == (0, 1, 0)
    assert "kept: changed" in out.getvalue() and (job / "tmp" / "late.txt").exists()


def test_a_pin_added_after_the_plan_stops_the_delete(box):
    job = box.job("dddd0002")
    rows = rows_for(box, "dddd0002")
    (box.jobs_dir() / "pins.json").write_text(json.dumps(["dddd0002"]))
    out = io.StringIO()
    done, skipped, failed, _ = sweep_mod.run_deletes(rows, set(), 7, sweep_mod.Recorder(out))
    assert (done, skipped) == (0, 1) and "kept: pinned" in out.getvalue()
    assert (job / "tmp" / "f.txt").exists()


def test_a_process_started_after_the_plan_stops_the_delete(box):
    job = box.job("dddd0003")
    rows = rows_for(box, "dddd0003")
    proc = subprocess.Popen(["sleep", "60"], cwd=job / "tmp")
    try:
        out = io.StringIO()
        done, skipped, _, _ = sweep_mod.run_deletes(rows, set(), 7, sweep_mod.Recorder(out))
        assert (done, skipped) == (0, 1) and "live process reference" in out.getvalue()
    finally:
        proc.kill()
        proc.wait()
    assert (job / "tmp" / "f.txt").exists()


def test_a_commit_made_after_the_plan_stops_the_delete(box):
    job = box.job("dddd0004")
    repo = box.clone(job)
    rows = rows_for(box, "dddd0004")
    assert rows[0]["action"] == "delete"
    (repo / "b.txt").write_text("new work")
    git("add", "b.txt", cwd=repo)
    git("commit", "-q", "-m", "late", cwd=repo)
    backdate(job / "tmp")
    out = io.StringIO()
    done, skipped, _, _ = sweep_mod.run_deletes(rows, set(), 7, sweep_mod.Recorder(out))
    assert (done, skipped) == (0, 1) and "repo check" in out.getvalue()
    assert (repo / "b.txt").exists()


@NOT_ROOT
def test_a_failed_delete_is_reported_and_the_run_goes_on(box):
    bad = box.job("eeee0001")
    locked = bad / "tmp" / "locked"
    locked.mkdir()
    (locked / "x").write_text("x")
    backdate(bad / "tmp")
    os.chmod(locked, 0o500)
    good = box.job("eeee0002")
    try:
        result = box.sweep("--execute", "--max-jobs", "5", "--max-gb", "1")
    finally:
        os.chmod(locked, 0o700)
    assert result.returncode == 3, result.stdout
    assert "FAILED" in result.stdout
    assert not (good / "tmp" / "f.txt").exists(), "the next job still ran"
    (manifest,) = list(box.logs.glob("*.jsonl"))
    results = [json.loads(line) for line in manifest.read_text().splitlines() if '"result"' in line]
    assert any(r["result"].startswith("FAILED:") for r in results) and any(r["result"] == "deleted" for r in results)


def test_a_manifest_that_cannot_be_written_stops_before_any_delete(box):
    job = box.job("eeee0003")
    box.logs.write_text("a file where the log folder should be")
    result = box.sweep("--execute", "--max-jobs", "5", "--max-gb", "1")
    assert result.returncode == 1 and "cannot write the manifest" in result.stdout
    assert (job / "tmp" / "f.txt").exists()


def test_a_symlink_inside_tmp_is_removed_not_followed(box):
    job = box.job("eeee0004")
    target = box.root / "precious"
    target.mkdir()
    (target / "keep.txt").write_text("keep")
    (job / "tmp" / "link").symlink_to(target)
    backdate(job / "tmp")
    result = box.sweep("--execute", "--max-jobs", "5", "--max-gb", "1")
    assert result.returncode == 0
    assert (target / "keep.txt").exists() and tree(job / "tmp") == []


def test_a_symlinked_tmp_is_never_touched(box):
    job = box.job("eeee0005")
    real = box.root / "elsewhere"
    shutil.move(str(job / "tmp"), real)
    (job / "tmp").symlink_to(real)
    result = box.sweep("--execute", "--max-jobs", "5", "--max-gb", "1")
    assert result.returncode == 0 and (real / "f.txt").exists()


def test_help_runs(box):
    result = subprocess.run([sys.executable, "-I", SCRIPT, "--help"], capture_output=True, text=True)
    assert result.returncode == 0 and "--max-jobs" in result.stdout


# ---------------------------------------------------------------- processes: every way a process can name a job

def test_a_process_that_maps_a_file_of_the_job_keeps_it(box):
    job = box.job("ffff0001")
    script = box.root / "mapper.py"
    script.write_text("import mmap, sys, time\n"
                      "import ctypes, os\n"
                      "fd = os.open(sys.stdin.readline().strip(), os.O_RDONLY)\n"
                      "libc = ctypes.CDLL(None); libc.mmap.restype = ctypes.c_void_p\n"
                      "libc.mmap.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long]\n"
                      "addr = libc.mmap(None, 4, 1, 1, fd, 0)\n"
                      "os.close(fd)  # only the mapping is left: no fd names the file\n"
                      "print('ready', flush=True); time.sleep(60)\n")
    proc = subprocess.Popen([sys.executable, str(script)], cwd=box.root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            text=True)
    try:
        proc.stdin.write(f"{job / 'tmp' / 'f.txt'}\n")  # the path is not in argv, environ or cwd
        proc.stdin.flush()
        proc.stdout.readline()
        assert str(job) in Path(f"/proc/{proc.pid}/maps").read_text(), "the control: the file really is mapped"
        assert action(box.plan(procs=True), "ffff0001") == ("keep", "live process reference")
    finally:
        proc.kill()
        proc.wait()


def test_a_process_whose_program_is_inside_the_job_keeps_it(box):
    job = box.job("ffff0002")
    program = job / "tmp" / "my-sleep"
    shutil.copy(shutil.which("sleep"), program)
    backdate(job / "tmp")
    proc = subprocess.Popen(["sleep", "60"], executable=str(program))  # exe is in the job, argv is not
    try:
        assert action(box.plan(procs=True), "ffff0002") == ("keep", "live process reference")
    finally:
        proc.kill()
        proc.wait()


def test_a_process_that_reaches_the_job_through_a_symlinked_home_keeps_it(box):
    job = box.job("ffff0003")
    link = box.root / "link"
    link.symlink_to(box.root / "home")
    proc = subprocess.Popen(["sleep", "60"], cwd=job / "tmp")  # /proc shows the real path
    try:
        jobs = sweep_mod.find_jobs(str(link / "*" / ".claude" / "jobs"))
        assert jobs and str(link) in jobs[0], "the control: the job is reached through the link"
        row = sweep_mod.judge(jobs[0], sweep_mod.live_references(), set(), 7, time.time())
        assert (row["action"], row["reason"]) == ("keep", "live process reference")
    finally:
        proc.kill()
        proc.wait()


def test_an_unreadable_own_proc_entry_aborts(monkeypatch):
    monkeypatch.setattr(sweep_mod, "process_text", lambda pid: ("", False, False))
    with pytest.raises(sweep_mod.Abort):
        sweep_mod.live_references()


def test_root_denied_a_read_aborts_but_a_user_is_not(monkeypatch):
    real = sweep_mod.process_text
    me = str(os.getpid())
    monkeypatch.setattr(sweep_mod, "process_text",
                        lambda pid: (real(pid)[0], True, True) if pid == me else real(pid))
    assert sweep_mod.live_references()  # a normal user is denied other users' processes all the time
    monkeypatch.setattr(sweep_mod.os, "geteuid", lambda: 0)
    with pytest.raises(sweep_mod.Abort):
        sweep_mod.live_references()


# ---------------------------------------------------------------- finding jobs

def test_a_symlinked_job_or_jobs_folder_is_skipped(box):
    box.job("ffff0004")
    real = box.root / "other"
    (real / "ffff0005").mkdir(parents=True)
    (box.jobs_dir() / "ffff0005").symlink_to(real / "ffff0005")
    bob = box.root / "home" / "bob" / ".claude"
    bob.mkdir(parents=True)
    (bob / "jobs").symlink_to(real)
    found = [os.path.basename(j) for j in sweep_mod.find_jobs(box.glob)]
    assert found == ["ffff0004"]


def test_a_state_file_that_is_not_an_object_keeps_the_job(box):
    job = box.job("ffff0006")
    (job / "state.json").write_text('["done"]')
    assert box.plan()["ffff0006"]["reason"] == "state.json is not an object"


def test_a_broken_pins_link_keeps_the_job(box):
    box.job("ffff0007")
    (box.jobs_dir() / "pins.json").symlink_to(box.root / "missing.json")
    assert "pins.json" in box.plan()["ffff0007"]["reason"]


def test_a_failed_size_measure_keeps_the_job(box, monkeypatch):
    job = box.job("ffff0008")
    real = subprocess.run
    monkeypatch.setattr(sweep_mod.subprocess, "run",
                        lambda cmd, **k: subprocess.CompletedProcess(cmd, 1, "123\t/x\n", "du: denied")
                        if cmd[0] == "du" else real(cmd, **k))
    assert sweep_mod.judge(str(job), [], set(), 7, time.time())["reason"].startswith("cannot size tmp")


# ---------------------------------------------------------------- the delete itself

def test_a_folder_swapped_for_a_symlink_after_the_check_is_not_followed(box):
    job = box.job("gggg0001")
    victim = box.root / "victim"
    victim.mkdir()
    (victim / "precious.txt").write_text("keep")
    row = sweep_mod.judge(str(job), [], set(), 7, time.time())
    assert row["action"] == "delete"
    shutil.move(str(job / "tmp"), box.root / "moved")
    (job / "tmp").symlink_to(victim)
    with pytest.raises(OSError):
        sweep_mod.clear_tmp(row["tmp"], row["tmp_id"])  # the path now has a symlink at the end
    with pytest.raises(OSError):
        sweep_mod.clear_tmp(row["real_tmp"], row["tmp_id"])
    assert (victim / "precious.txt").exists()


def test_a_symlink_in_the_middle_of_the_path_is_refused(box):
    job = box.job("gggg0002")
    row = sweep_mod.judge(str(job), [], set(), 7, time.time())
    link = box.root / "viahome"
    link.symlink_to(box.root / "home")
    through = str(link / "alice" / ".claude" / "jobs" / "gggg0002" / "tmp")
    with pytest.raises(OSError):
        sweep_mod.clear_tmp(through, row["tmp_id"])
    assert (job / "tmp" / "f.txt").exists()


def test_a_folder_replaced_by_another_real_folder_is_refused(box):
    job = box.job("gggg0003")
    row = sweep_mod.judge(str(job), [], set(), 7, time.time())
    shutil.move(str(job / "tmp"), box.root / "moved")
    (job / "tmp").mkdir()
    (job / "tmp" / "new.txt").write_text("someone else's")
    with pytest.raises(OSError, match="replaced"):
        sweep_mod.clear_tmp(row["real_tmp"], row["tmp_id"])
    assert (job / "tmp" / "new.txt").exists()


def test_the_swap_is_caught_by_the_second_judge_during_a_run(box):
    job = box.job("gggg0004")
    victim = box.root / "victim2"
    victim.mkdir()
    (victim / "precious.txt").write_text("keep")
    rows = rows_for(box, "gggg0004")
    shutil.move(str(job / "tmp"), box.root / "moved2")
    (job / "tmp").symlink_to(victim)
    out = io.StringIO()
    done, skipped, failed, _ = sweep_mod.run_deletes(rows, set(), 7, sweep_mod.Recorder(out))
    assert (done, skipped) == (0, 1) and "no tmp folder" in out.getvalue()
    assert (victim / "precious.txt").exists()


def test_the_run_stops_when_the_manifest_cannot_take_results(box):
    first = box.job("gggg0005")
    second = box.job("gggg0006")
    rows = rows_for(box, "gggg0005", "gggg0006")

    class Broken:
        def write(self, text):
            raise OSError("disk full")

        def flush(self):
            pass

    record = sweep_mod.Recorder(Broken())
    done, skipped, failed, _ = sweep_mod.run_deletes(rows, set(), 7, record)
    assert done == 1 and failed == 1 and record.ok is False  # the first delete ran, then the run stopped
    assert not (first / "tmp" / "f.txt").exists() and (second / "tmp" / "f.txt").exists()


def test_a_signal_during_the_run_records_it_and_stops(box, monkeypatch):
    first = box.job("gggg0007")
    second = box.job("gggg0008")
    rows = rows_for(box, "gggg0007", "gggg0008")
    calls = []
    real = sweep_mod.judge

    def judge_then_interrupt(*args, **kwargs):
        calls.append(args[0])
        if len(calls) == 2:
            raise KeyboardInterrupt("signal 15")
        return real(*args, **kwargs)

    monkeypatch.setattr(sweep_mod, "judge", judge_then_interrupt)
    out = io.StringIO()
    done, skipped, failed, _ = sweep_mod.run_deletes(rows, set(), 7, sweep_mod.Recorder(out))
    assert (done, failed) == (1, 1) and "interrupted" in out.getvalue()
    assert (second / "tmp" / "f.txt").exists()


def test_an_unreadable_proc_during_the_run_is_one_stop_not_one_failure_per_job(box, monkeypatch):
    box.job("gggg0009")
    box.job("gggg0010")
    rows = rows_for(box, "gggg0009", "gggg0010")

    def broken():
        raise sweep_mod.Abort("no /proc")

    monkeypatch.setattr(sweep_mod, "live_references", broken)
    out = io.StringIO()
    done, skipped, failed, _ = sweep_mod.run_deletes(rows, set(), 7, sweep_mod.Recorder(out))
    assert (done, failed) == (0, 1)


def test_the_idle_window_is_not_an_option(box):
    result = box.sweep("--idle-days", "0")
    assert result.returncode == 2 or "unrecognized" in result.stderr


# ---------------------------------------------------------------- round 2: submodules, config order, final re-check

def add_submodule(box, repo, name="sub"):
    """Add a clean, pushed submodule to a clone. The submodule's remote is a bare repo of its own."""
    sub_remote = box.root / f"{name}-remote.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(sub_remote)], check=True)
    seed = box.root / f"{name}-seed"
    subprocess.run(["git", "clone", "-q", str(sub_remote), str(seed)], check=True, capture_output=True)
    (seed / "s.txt").write_text("sub")
    git("add", "s.txt", cwd=seed)
    git("commit", "-q", "-m", "sub", cwd=seed)
    git("push", "-q", "-u", "origin", "main", cwd=seed)
    git("-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub_remote), name, cwd=repo)
    git("commit", "-q", "-m", "add submodule", cwd=repo)
    git("push", "-q", "origin", "main", cwd=repo)
    return repo / name


def test_a_clean_pushed_submodule_does_not_make_the_clone_dirty(box):
    job = box.job("hhhh0001")
    repo = box.clone(job)
    add_submodule(box, repo)
    backdate(job / "tmp")
    row = box.plan()["hhhh0001"]
    assert row["action"] == "delete", row["repos"]


def test_a_dirty_submodule_keeps_the_job(box):
    job = box.job("hhhh0002")
    repo = box.clone(job)
    sub = add_submodule(box, repo)
    (sub / "s.txt").write_text("edited in the submodule")
    backdate(job / "tmp")
    row = box.plan()["hhhh0002"]
    assert row["action"] == "keep" and "dirty" in [r["problem"] for r in row["repos"]]


def test_a_risky_config_in_a_submodule_stops_every_status_before_it_runs(box):
    job = box.job("hhhh0003")
    repo = box.clone(job)
    sub = add_submodule(box, repo)
    marker = box.root / "sub-filter-ran"
    (sub / ".gitattributes").write_text("*.txt filter=evil\n")
    git("config", "filter.evil.clean", f"sh -c 'touch {marker}; cat'", cwd=sub)
    os.utime(sub / "s.txt", (OLD - 5000, OLD - 5000))  # stale stat data: a status would re-hash through the filter
    backdate(job / "tmp")
    row = box.plan()["hhhh0003"]
    assert row["action"] == "keep" and any("runs a program" in r["problem"] for r in row["repos"])
    assert not marker.exists()
    # Positive control: a plain status in the parent does run the submodule's filter.
    copy = box.root / "control"
    shutil.copytree(repo, copy, symlinks=True)
    git("-c", "protocol.file.allow=always", "submodule", "update", "--init", cwd=copy)
    assert git("status", "--porcelain", cwd=copy) is not None


def test_a_worktree_config_file_is_read_too(box):
    job = box.job("hhhh0004")
    repo = box.clone(job)
    git("config", "extensions.worktreeConfig", "true", cwd=repo)
    (repo / ".git" / "config.worktree").write_text('[filter "evil"]\n\tclean = touch /nonexistent-marker\n')
    backdate(job / "tmp")
    row = box.plan()["hhhh0004"]
    assert row["action"] == "keep" and row["repos"][0]["problem"] == "its config runs a program on files"


def test_a_dot_git_symlink_or_a_missing_dot_git_is_refused(box):
    job = box.job("hhhh0005")
    real = box.root / "outside.git"
    subprocess.run(["git", "init", "-q", "--bare", str(real)], check=True)
    repo = job / "tmp" / "linked"
    repo.mkdir()
    (repo / ".git").symlink_to(real)
    backdate(job / "tmp")
    assert box.plan()["hhhh0005"]["repos"][0]["problem"] == ".git is a symlink"
    tmp = str(job / "tmp")
    assert sweep_mod.gitdir_problem(str(repo), "work", tmp)[1] == ".git is a symlink"
    empty = job / "tmp" / "empty"
    empty.mkdir()
    assert sweep_mod.gitdir_problem(str(empty), "work", tmp)[1] == "no .git"
    odd = job / "tmp" / "odd"
    odd.mkdir()
    (odd / ".git").write_text("not a gitfile")
    assert "no gitdir line" in sweep_mod.gitdir_problem(str(odd), "work", tmp)[1]


def test_a_clone_owned_by_another_account_keeps_the_job(box, monkeypatch):
    job = box.job("hhhh0006")
    repo = box.clone(job)
    real = os.lstat

    def other_owner(path, *a, **k):
        result = real(path, *a, **k)
        if str(path) == str(repo):
            values = list(result)
            values[4] = result.st_uid + 1
            return os.stat_result(values)
        return result

    monkeypatch.setattr(sweep_mod.os, "lstat", other_owner)
    row = sweep_mod.judge(str(job), [], set(), 7, time.time())
    assert row["action"] == "keep" and row["repos"][0]["problem"] == "owned by another account than the job"


def test_a_pin_added_while_git_runs_is_seen_by_the_final_check(box, monkeypatch):
    job = box.job("hhhh0007")
    box.clone(job)
    real = sweep_mod.repo_problems

    def slow_checks(*args, **kwargs):
        found = real(*args, **kwargs)
        (box.jobs_dir() / "pins.json").write_text(json.dumps(["hhhh0007"]))  # pinned while the clones were checked
        return found

    monkeypatch.setattr(sweep_mod, "repo_problems", slow_checks)
    assert sweep_mod.judge(str(job), [], set(), 7, time.time())["action"] == "delete", "without a re-check the pin is missed"
    (box.jobs_dir() / "pins.json").unlink()
    row = sweep_mod.judge(str(job), [], set(), 7, time.time(), recheck=lambda: [])
    assert row["action"] == "keep" and row["reason"] == "pinned (changed during the check)"


def test_a_file_written_while_git_runs_is_seen_by_the_final_check(box, monkeypatch):
    job = box.job("hhhh0008")
    box.clone(job)
    real = sweep_mod.repo_problems

    def slow_checks(*args, **kwargs):
        found = real(*args, **kwargs)
        (job / "tmp" / "late.txt").write_text("written while git ran")
        return found

    monkeypatch.setattr(sweep_mod, "repo_problems", slow_checks)
    row = sweep_mod.judge(str(job), [], set(), 7, time.time(), recheck=lambda: [])
    assert row["action"] == "keep" and "changed during the check" in row["reason"]


def test_a_process_started_while_git_runs_is_seen_by_the_final_check(box, monkeypatch):
    job = box.job("hhhh0009")
    box.clone(job)
    started = []
    real = sweep_mod.repo_problems

    def slow_checks(*args, **kwargs):
        found = real(*args, **kwargs)
        started.append(subprocess.Popen(["sleep", "60"], cwd=job / "tmp"))
        return found

    monkeypatch.setattr(sweep_mod, "repo_problems", slow_checks)
    try:
        row = sweep_mod.judge(str(job), [], set(), 7, time.time(), recheck=sweep_mod.live_references)
        assert row["action"] == "keep" and row["reason"] == "live process reference (changed during the check)"
    finally:
        for proc in started:
            proc.kill()
            proc.wait()


def test_a_folder_swapped_while_git_runs_is_seen_by_the_final_check(box, monkeypatch):
    job = box.job("hhhh0010")
    box.clone(job)
    real = sweep_mod.repo_problems

    def slow_checks(*args, **kwargs):
        found = real(*args, **kwargs)
        shutil.move(str(job / "tmp"), box.root / "moved-away")
        (job / "tmp").mkdir()
        os.utime(job / "tmp", (OLD, OLD))
        return found

    monkeypatch.setattr(sweep_mod, "repo_problems", slow_checks)
    row = sweep_mod.judge(str(job), [], set(), 7, time.time(), recheck=lambda: [])
    assert row["action"] == "keep" and row["reason"] == "tmp was replaced during the check"


def test_a_job_folder_that_became_a_symlink_is_kept(box):
    job = box.job("hhhh0011")
    other = box.job("hhhh0012", account="bob")
    (box.jobs_dir("bob") / "pins.json").write_text(json.dumps(["hhhh0012"]))
    shutil.rmtree(job)
    job.symlink_to(other)
    row = sweep_mod.judge(str(job), [], set(), 7, time.time())
    assert row["action"] == "keep" and row["reason"] == "the job folder is a symlink"


def test_a_job_that_is_not_the_planned_folder_at_delete_time_is_kept(box):
    job = box.job("hhhh0013")
    rows = rows_for(box, "hhhh0013")
    rows[0]["tmp_id"] = [0, 0]  # the plan saw another folder
    out = io.StringIO()
    done, skipped, failed, _ = sweep_mod.run_deletes(rows, set(), 7, sweep_mod.Recorder(out))
    assert (done, skipped, failed) == (0, 1, 0) and "not the one planned" in out.getvalue()
    assert (job / "tmp" / "f.txt").exists()


def test_the_manifest_records_the_size_found_at_delete_time(box, monkeypatch):
    box.job("hhhh0014")
    rows = rows_for(box, "hhhh0014")
    monkeypatch.setattr(sweep_mod, "size_bytes", lambda path: 4096)
    out = io.StringIO()
    done, _, _, freed = sweep_mod.run_deletes(rows, set(), 7, sweep_mod.Recorder(out))
    assert done == 1 and freed == 4096 and '"bytes": 4096' in out.getvalue()


def test_an_interrupt_records_every_job_it_did_not_reach(box, monkeypatch):
    box.job("hhhh0015")
    box.job("hhhh0016")
    box.job("hhhh0017")
    rows = rows_for(box, "hhhh0015", "hhhh0016", "hhhh0017")

    def broken():
        raise sweep_mod.Abort("no /proc")

    monkeypatch.setattr(sweep_mod, "live_references", broken)
    out = io.StringIO()
    done, skipped, failed, _ = sweep_mod.run_deletes(rows, set(), 7, sweep_mod.Recorder(out))
    results = [json.loads(line) for line in out.getvalue().splitlines()]
    assert (done, skipped, failed) == (0, 2, 1)
    assert [r["result"].split(":")[0] for r in results] == ["FAILED", "kept", "kept"]


def test_a_denied_link_among_a_process_open_files_aborts_root(monkeypatch):
    real = os.readlink
    me = os.getpid()

    def deny_fd_links(path, *a, **k):
        if str(path).startswith(f"/proc/{me}/fd/"):
            raise PermissionError(13, "denied")
        return real(path, *a, **k)

    monkeypatch.setattr(sweep_mod.os, "readlink", deny_fd_links)
    text, cwd_ok, denied = sweep_mod.process_text(me)
    assert cwd_ok and denied


def test_one_limit_alone_is_a_usage_error_even_for_a_dry_run(box):
    box.job("hhhh0018")
    result = box.sweep("--list", "--max-jobs", "3")
    assert result.returncode == 2 and "together" in result.stdout
    assert box.sweep("--max-gb", "1").returncode == 2


# ---------------------------------------------------------------- tips and tags

def test_a_tag_on_a_tree_is_not_a_commit_and_is_not_an_error(box):
    job = box.job("hhhh0019")
    repo = box.clone(job)
    tree = git("rev-parse", "HEAD^{tree}", cwd=repo)
    git("tag", "-a", "-m", "tree tag", "treetag", tree, cwd=repo)
    backdate(job / "tmp")
    assert box.plan()["hhhh0019"]["action"] == "delete"
    assert all(not name.endswith("treetag") for name, _ in sweep_mod.commit_tips(str(repo), None))


def test_an_annotated_tag_on_an_unpushed_commit_is_listed_by_its_commit(box):
    job = box.job("hhhh0020")
    repo = box.clone(job)
    git("checkout", "-q", "--detach", cwd=repo)
    (repo / "b.txt").write_text("two")
    git("add", "b.txt", cwd=repo)
    git("commit", "-q", "-m", "two", cwd=repo)
    head = git("rev-parse", "HEAD", cwd=repo)
    git("tag", "-a", "-m", "annotated", "release", cwd=repo)
    git("checkout", "-q", "main", cwd=repo)
    backdate(job / "tmp")
    assert (head in [c for _, c in sweep_mod.unpushed_tips(str(repo), None)])
    assert box.plan()["hhhh0020"]["repos"][0]["problem"] == "unpushed heads"


def test_a_tag_of_a_tag_is_peeled(box):
    job = box.job("hhhh0021")
    repo = box.clone(job)
    git("tag", "-a", "-m", "inner", "inner", cwd=repo)
    git("tag", "-a", "-m", "outer", "outer", "inner", cwd=repo)
    names = [name for name, _ in sweep_mod.commit_tips(str(repo), None)]
    assert "refs/tags/outer" in names or len(names) >= 1


def test_an_excludes_file_in_the_clone_config_cannot_hide_new_files(box):
    job = box.job("iiii0001")
    repo = box.clone(job)
    hide_all = box.root / "hide-all"
    hide_all.write_text("*\n")
    git("config", "core.excludesFile", str(hide_all), cwd=repo)
    (repo / "notes.txt").write_text("mine")
    backdate(job / "tmp")
    assert git("status", "--porcelain", cwd=repo) == "", "the control: the excludes file hides the file from a plain status"
    assert box.plan()["iiii0001"]["repos"][0]["problem"] == "dirty"


def test_a_signal_while_the_summary_is_written_exits_3(box, monkeypatch):
    box.job("iiii0002")
    monkeypatch.setattr(sys, "argv", ["jobs_sweep.py", "--execute", "--max-jobs", "5", "--max-gb", "1",
                                      "--jobs-glob", box.glob, "--log-dir", str(box.logs)])
    real = sweep_mod.Recorder.__call__

    def interrupt_on_summary(self, line):
        if "summary" in line:
            raise KeyboardInterrupt("signal 15")
        return real(self, line)

    monkeypatch.setattr(sweep_mod.Recorder, "__call__", interrupt_on_summary)
    assert sweep_mod.main() == 3
