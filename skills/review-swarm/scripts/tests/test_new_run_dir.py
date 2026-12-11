"""Tests for new-run-dir.sh: two runs never share output files."""
from __future__ import annotations

import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys

SCRIPTS = Path(__file__).resolve().parents[1]
NEW_RUN = SCRIPTS / "new-run-dir.sh"
POSTPANEL = SCRIPTS / "postpanel.sh"
NAMES = ("fable-out.txt", "gemini-out.txt", "codex-out.txt", "refs-before.txt", "panel-start.txt")


def new_run(base: Path, cwd: Path | None = None, env: dict | None = None) -> subprocess.CompletedProcess:
    clean = {k: v for k, v in os.environ.items() if not k.startswith("REVIEW_BUDGET")}
    return subprocess.run(["bash", str(NEW_RUN), str(base)], capture_output=True, text=True,
                          cwd=str(cwd or base.parent), env={**clean, **(env or {})})


def test_prints_a_new_existing_folder_under_the_base(tmp_path):
    result = new_run(tmp_path / "scratch")  # base is created when missing
    assert result.returncode == 0, result.stderr
    run = Path(result.stdout.strip())
    assert run.is_dir()
    assert run.parent == tmp_path / "scratch"
    assert run.name.startswith("swarm-")


def test_parallel_runs_get_distinct_folders_and_keep_their_own_files(tmp_path):
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: new_run(tmp_path), range(8)))
    runs = [Path(r.stdout.strip()) for r in results]
    assert all(r.returncode == 0 for r in results)
    assert len(set(runs)) == 8
    for i, run in enumerate(runs):
        for name in NAMES:
            (run / name).write_text(f"run {i}\n", encoding="utf-8")
    for i, run in enumerate(runs):
        for name in NAMES:
            assert (run / name).read_text(encoding="utf-8") == f"run {i}\n"


def test_positive_control_a_shared_folder_does_overwrite(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    (shared / "fable-out.txt").write_text("run A\n", encoding="utf-8")
    (shared / "fable-out.txt").write_text("run B\n", encoding="utf-8")
    assert (shared / "fable-out.txt").read_text(encoding="utf-8") == "run B\n"  # the bug this fixes


def test_postpanel_in_one_run_does_not_see_the_other_runs_baseline(tmp_path):
    repo = tmp_path / "repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    a = Path(new_run(tmp_path / "s").stdout.strip())
    b = Path(new_run(tmp_path / "s").stdout.strip())
    (a / "refs-before.txt").write_text("", encoding="utf-8")  # only run A recorded a baseline
    result = subprocess.run(
        ["bash", str(POSTPANEL), str(repo), "demo", str(b)], capture_output=True, text=True
    )
    assert result.returncode == 2
    assert "refs-before.txt" in result.stderr


def test_relative_base_still_prints_an_absolute_path(tmp_path):
    result = subprocess.run(["bash", str(NEW_RUN), "scratch"], capture_output=True, text=True, cwd=tmp_path)
    assert result.returncode == 0, result.stderr
    assert Path(result.stdout.strip()).is_absolute()
    assert Path(result.stdout.strip()).parent.samefile(tmp_path / "scratch")


def test_basename_is_a_valid_snapshot_slug_and_two_runs_get_two_snapshot_sets(tmp_path):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    origin, repo = tmp_path / "o.git", tmp_path / "repo"
    subprocess.run(["git", "init", "-q", "--bare", str(origin)], check=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", str(origin)], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "--allow-empty", "-m", "x"], check=True, env=env)
    runs = [Path(new_run(tmp_path / "s").stdout.strip()) for _ in range(2)]
    for run in runs:
        result = subprocess.run(
            ["bash", str(SCRIPTS / "snapshots.sh"), str(repo), run.name, "HEAD", str(run), "codex"],
            capture_output=True, text=True, env=env,
        )
        assert result.returncode == 0, result.stderr
        assert (run / "refs-before.txt").is_file() and (run / "panel-start.txt").is_file()
        assert (repo / ".claude" / "worktrees" / f"review-{run.name}-codex").is_dir()
    assert runs[0].name != runs[1].name


def test_rejects_missing_or_empty_argument(tmp_path):
    assert subprocess.run(["bash", str(NEW_RUN)], capture_output=True).returncode == 2
    assert subprocess.run(["bash", str(NEW_RUN), ""], capture_output=True).returncode == 2


BUDGET = SCRIPTS / "review_budget.py"


def init_budget(path: Path, n: int) -> None:
    path.write_text("# build\n", encoding="utf-8")
    subprocess.run([sys.executable, str(BUDGET), "init", str(path), "--budget", str(n)], check=True, capture_output=True)


def test_each_run_folder_counts_one_round_and_the_one_past_the_budget_is_refused(tmp_path):
    rb = tmp_path / "rb.md"
    init_budget(rb, 2)
    env = {"REVIEW_BUDGET_FILE": str(rb)}
    for k in (1, 2):
        r = new_run(tmp_path / "scratch", env=env)
        assert r.returncode == 0, r.stderr
        assert f"ROUND {k} OF 2" in r.stderr
    before = sorted(p.name for p in (tmp_path / "scratch").iterdir())
    r = new_run(tmp_path / "scratch", env=env)  # positive control: over budget must refuse
    assert r.returncode == 3 and "no panel was started" in r.stderr and r.stdout.strip() == ""
    assert sorted(p.name for p in (tmp_path / "scratch").iterdir()) == before  # no folder made


def test_a_broken_record_refuses_the_run(tmp_path):
    rb = tmp_path / "rb.md"
    rb.write_text("# no section\n", encoding="utf-8")
    r = new_run(tmp_path / "scratch", env={"REVIEW_BUDGET_FILE": str(rb)})
    assert r.returncode == 2 and r.stdout.strip() == ""


def test_review_budget_repo_counts_the_target_clones_runbook(tmp_path):
    target = tmp_path / "target"
    subprocess.run(["git", "init", "-q", "-b", "main", str(target)], check=True, capture_output=True)
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    subprocess.run(["git", "-C", str(target), "commit", "-q", "--allow-empty", "-m", "base"], check=True,
                   capture_output=True, env=env)
    subprocess.run(["git", "-C", str(target), "update-ref", "refs/remotes/origin/main", "HEAD"], check=True,
                   capture_output=True)  # a base to find the merge base with; the record below is untracked
    rb = target / "docs" / "plans" / "x-runbook.md"
    rb.parent.mkdir(parents=True)
    init_budget(rb, 1)
    other = tmp_path / "elsewhere"
    other.mkdir()
    env = {"REVIEW_BUDGET_REPO": str(target)}
    r = new_run(tmp_path / "scratch", cwd=other, env=env)
    assert r.returncode == 0, r.stderr
    assert "| 1 |" in rb.read_text(encoding="utf-8")  # the target's runbook was counted
    assert new_run(tmp_path / "scratch", cwd=other, env=env).returncode == 3  # positive control: spent
