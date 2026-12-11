"""Tests for plan_growth_check.py: a plan that grew past its go must be flagged (exit 3); one that did not, not."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "plan_growth_check.py"

FIRST = """# Plan

## Task List
### Task 1: A
Run `scripts/a.py --dry-run`.
### Task 2: B
### Checkpoint A: check
### Task 3: C
"""


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True)


def plan(tmp_path: Path, name: str, text: str) -> str:
    p = tmp_path / name
    p.write_text(text, encoding="utf-8")
    return str(p)


def test_same_size_plan_is_ok(tmp_path):
    p = plan(tmp_path, "p.md", FIRST)
    r = run(p, "--first-draft-tasks", "3", "--baseline", p)
    assert r.returncode == 0 and "OK: 3 tasks" in r.stdout


def test_positive_control_more_tasks_exits_3_and_prints_the_new_go_line(tmp_path):
    p = plan(tmp_path, "p.md", FIRST + "### Task 4: D\n### Task 5: E\n")
    r = run(p, "--first-draft-tasks", "3", "--rounds", "2")
    assert r.returncode == 3
    assert "tasks 3 -> 5 (+2)" in r.stdout
    assert "go = build 5 tasks (was 3), up to 2 review rounds" in r.stdout


def test_fewer_tasks_is_ok(tmp_path):
    p = plan(tmp_path, "p.md", FIRST)
    assert run(p, "--first-draft-tasks", "9").returncode == 0


def test_new_flag_script_and_dependency_exit_3_even_with_the_same_task_count(tmp_path):
    base = plan(tmp_path, "first.md", FIRST)
    grown = plan(tmp_path, "p.md", FIRST + "Also `scripts/b.sh --force` and `pip install requests`.\n")
    r = run(grown, "--first-draft-tasks", "3", "--baseline", base)
    assert r.returncode == 3
    assert "--force" in r.stdout and "scripts/b.sh" in r.stdout and "requests" in r.stdout


def test_flags_already_in_the_first_draft_are_not_new(tmp_path):
    base = plan(tmp_path, "first.md", FIRST)
    same = plan(tmp_path, "p.md", FIRST.replace("Run", "First run"))
    assert run(same, "--first-draft-tasks", "3", "--baseline", base).returncode == 0


def test_without_a_baseline_it_says_the_surface_was_not_compared(tmp_path):
    r = run(plan(tmp_path, "p.md", FIRST), "--first-draft-tasks", "3")
    assert r.returncode == 0 and "not compared" in r.stdout


def test_unreadable_or_taskless_plan_fails_closed(tmp_path):
    assert run(str(tmp_path / "missing.md"), "--first-draft-tasks", "3").returncode == 2
    assert run(plan(tmp_path, "empty.md", "# nothing\n"), "--first-draft-tasks", "3").returncode == 2
    assert run(plan(tmp_path, "p.md", FIRST), "--first-draft-tasks", "3", "--baseline",
               str(tmp_path / "nope.md")).returncode == 2


def test_checkpoints_do_not_count_as_tasks(tmp_path):
    p = plan(tmp_path, "p.md", FIRST + "### Checkpoint B: x\n### Checkpoint C: y\n")
    assert run(p, "--first-draft-tasks", "3").returncode == 0
