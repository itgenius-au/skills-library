"""Tests for review_budget.py: the per-build review round counter."""
from __future__ import annotations

import os
import pty
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "review_budget.py"


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(SCRIPT), *args], capture_output=True, text=True)


def run_tty(args, typed, env=None):
    """Run with a real terminal on stdin and `typed` entered at the prompt (the approver at their terminal)."""
    master, slave = pty.openpty()
    proc = subprocess.Popen([sys.executable, str(SCRIPT), *args], stdin=slave, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, env={**os.environ, **(env or {})})
    os.close(slave)
    os.write(master, (typed + "\n").encode())
    out, err = proc.communicate(timeout=30)
    os.close(master)
    return subprocess.CompletedProcess(args, proc.returncode, out, err)


@pytest.fixture()
def runbook(tmp_path):
    path = tmp_path / "runbook.md"
    path.write_text("# A build\n\n## Decisions\n\nAsked: X. Planned: X.\n", encoding="utf-8")
    return path


def rows(path: Path) -> list[str]:
    return [line for line in path.read_text(encoding="utf-8").splitlines() if line[:4] in ("| 1 ", "| 2 ", "| 3 ")]


def test_init_then_status(runbook):
    r = run("init", str(runbook), "--budget", "4")
    assert r.returncode == 0, r.stderr
    assert "BUDGET 4 (set)" in r.stdout
    assert "## Decisions" in runbook.read_text(encoding="utf-8")
    r = run("status", str(runbook))
    assert r.returncode == 0
    assert r.stdout.strip() == "USED 0 OF 4 (REMAINING 4)"


def test_add_counts_until_the_budget_then_refuses_and_writes_nothing(runbook):
    run("init", str(runbook), "--budget", "2")
    assert run("add", str(runbook), "--kind", "plan", "--label", "plan swarm").stdout.strip() == "ROUND 1 OF 2"
    assert run("add", str(runbook), "--kind", "code", "--label", "phase 6").stdout.strip() == "ROUND 2 OF 2"
    before = runbook.read_text(encoding="utf-8")
    r = run("add", str(runbook), "--kind", "confirm", "--label", "confirming pass")
    assert r.returncode == 3
    assert r.stdout.startswith("OVER BUDGET: 2 of 2 rounds used.")
    assert runbook.read_text(encoding="utf-8") == before
    assert len(rows(runbook)) == 2


def test_init_is_idempotent_but_will_not_change_the_budget(runbook):
    run("init", str(runbook), "--budget", "4")
    r = run("init", str(runbook), "--budget", "4")
    assert r.returncode == 0 and "already set" in r.stdout
    r = run("init", str(runbook), "--budget", "9")
    assert r.returncode == 2
    assert "use raise" in r.stderr
    assert run("status", str(runbook)).stdout.startswith("USED 0 OF 4")


def test_raise_needs_a_higher_number_and_a_name(runbook):
    run("init", str(runbook), "--budget", "1")
    run("add", str(runbook), "--kind", "plan", "--label", "one")
    assert run("raise", str(runbook), "--to", "1", "--approved-by", "Approver").returncode == 2
    assert run("raise", str(runbook), "--to", "3", "--approved-by", "   ").returncode == 2
    assert run("raise", str(runbook), "--to", "3").returncode == 2
    r = run_tty(["raise", str(runbook), "--to", "3", "--approved-by", "Approver"], "Approver")
    assert r.returncode == 0, r.stderr
    assert "raised from 1" in r.stdout
    assert run("add", str(runbook), "--kind", "code", "--label", "two").stdout.strip() == "ROUND 2 OF 3"
    text = runbook.read_text(encoding="utf-8")
    assert "Budget: 3 rounds" in text and "approved by Approver" in text


def test_add_inserts_inside_the_section_not_at_the_end(tmp_path):
    path = tmp_path / "runbook.md"
    path.write_text("# B\n\n## Review budget\n\nBudget: 2 rounds\n\n| # | When (UTC) | Kind | What |\n"
                    "|---|---|---|---|\n\n## Follow-ups\n\n- later\n", encoding="utf-8")
    assert run("add", str(path), "--kind", "plan", "--label", "a | b").returncode == 0
    text = path.read_text(encoding="utf-8")
    assert text.index("| 1 |") < text.index("## Follow-ups")
    assert "a / b" in text
    assert text.rstrip().endswith("- later")


@pytest.mark.parametrize(
    "body, why",
    [
        ("", "no section"),
        ("## Review budget\n\n| # | When (UTC) | Kind | What |\n|---|---|---|---|\n", "no budget line"),
        ("## Review budget\n\nBudget: 2 rounds\n\nBudget: 3 rounds\n\n|---|\n", "two budget lines"),
        ("## Review budget\n\nBudget: 2 rounds\n\n|---|\n\n## Review budget\n\nBudget: 2 rounds\n\n|---|\n",
         "two sections"),
        ("## Review budget\n\nBudget: 4 rounds\n\n|---|\n| 1 | t | plan | a |\n| 3 | t | code | b |\n",
         "a gap in round numbers"),
        ("## Review budget\n\nBudget: 0 rounds\n\n|---|\n", "a zero budget"),
        ("## Review budget\n\nBudget: 2 rounds\n", "no table"),
    ],
)
def test_a_bad_section_fails_closed_with_exit_2(tmp_path, body, why):
    path = tmp_path / "runbook.md"
    path.write_text("# C\n\n" + body, encoding="utf-8")
    for args in (("status",), ("add", "--kind", "plan", "--label", "x")):
        r = run(args[0], str(path), *args[1:])
        assert r.returncode == 2, (why, r.stdout, r.stderr)
        assert "ROUND" not in r.stdout and "USED" not in r.stdout


def test_reformatted_round_rows_still_count(tmp_path):
    path = tmp_path / "runbook.md"
    path.write_text("# D\n\n## Review budget\n\nBudget: 3 rounds\n\n| # | When | Kind | What |\n| :--- | --- |\n"
                    "|1| t | plan | a |\n|  2  | t | code | b |\n", encoding="utf-8")
    assert run("status", str(path)).stdout.strip() == "USED 2 OF 3 (REMAINING 1)"


def test_an_unrecognised_row_fails_closed_instead_of_reading_as_room(tmp_path):
    path = tmp_path / "runbook.md"
    path.write_text("# E\n\n## Review budget\n\nBudget: 2 rounds\n\n| # | When | Kind | What |\n|---|---|---|---|\n"
                    "| 1 | t | plan | a |\n| two | t | code | b |\n", encoding="utf-8")
    for args in (("status",), ("add", "--kind", "code", "--label", "c")):
        r = run(args[0], str(path), *args[1:])
        assert r.returncode == 2
        assert "error: unrecognised table row" in r.stderr


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root ignores directory modes")
def test_a_write_failure_exits_2_with_a_message(runbook):
    run("init", str(runbook), "--budget", "2")
    runbook.parent.chmod(0o555)
    try:
        r = run("add", str(runbook), "--kind", "plan", "--label", "x")
    finally:
        runbook.parent.chmod(0o755)
    assert r.returncode == 2
    assert "error: cannot read or write" in r.stderr
    assert run("status", str(runbook)).stdout.startswith("USED 0 OF 2")


def test_usage_errors_exit_2(runbook, tmp_path):
    assert run("status", str(tmp_path / "missing.md")).returncode == 2
    run("init", str(runbook), "--budget", "2")
    r = run("add", str(runbook), "--kind", "lunch", "--label", "x")
    assert r.returncode == 2 and "error: argument --kind" in r.stderr
    assert run("add", str(runbook), "--kind", "plan", "--label", "  ").returncode == 2
    assert run("init", str(tmp_path / "x.md"), "--budget", "4").returncode == 2
    assert run("init", str(runbook), "--budget", "0").returncode == 2


# --- an agent cannot raise: the raise needs a person at a terminal, -------------------

def test_raise_without_a_terminal_is_refused_and_changes_nothing(runbook):
    run("init", str(runbook), "--budget", "1")
    before = runbook.read_text(encoding="utf-8")
    r = run("raise", str(runbook), "--to", "3", "--approved-by", "Approver")  # an agent: stdin is not a TTY
    assert r.returncode == 2 and "terminal" in r.stderr
    assert runbook.read_text(encoding="utf-8") == before


def test_raise_with_a_wrong_typed_name_is_refused(runbook):
    run("init", str(runbook), "--budget", "1")
    r = run_tty(["raise", str(runbook), "--to", "3", "--approved-by", "Approver"], "somebody else")
    assert r.returncode == 2 and "Budget: 1 rounds" in runbook.read_text(encoding="utf-8")


def test_a_raise_is_a_visible_row_and_lifts_the_count(runbook):
    run("init", str(runbook), "--budget", "1")
    run("add", str(runbook), "--kind", "code", "--label", "a")
    assert run("add", str(runbook), "--kind", "code", "--label", "b").returncode == 3  # positive control: spent
    r = run_tty(["raise", str(runbook), "--to", "2", "--approved-by", "Approver"], "Approver")
    assert r.returncode == 0, r.stderr
    assert "approved by Approver" in runbook.read_text(encoding="utf-8")
    assert run("add", str(runbook), "--kind", "code", "--label", "b").returncode == 0


# --- check: read-only, the same consistency checks the count runs --------------------------------------------------------

def test_check_ok_within_budget(runbook):
    run("init", str(runbook), "--budget", "2")
    run("add", str(runbook), "--kind", "code", "--label", "a")
    r = run("check", str(runbook))
    assert r.returncode == 0 and "OK: 1 of 2" in r.stdout


def over_budget_record(runbook):
    """A hand-edited record: 3 rounds against a budget of 2, no raise row (the positive control)."""
    run("init", str(runbook), "--budget", "3")
    for label in "abc":
        run("add", str(runbook), "--kind", "code", "--label", label)
    text = runbook.read_text(encoding="utf-8").replace("Budget: 3 rounds", "Budget: 2 rounds")
    runbook.write_text("\n".join(l for l in text.splitlines() if not l.startswith("Initial budget")) + "\n",
                       encoding="utf-8")  # an older record with no Initial line: only the round count can show it


def test_check_positive_control_over_budget_with_no_raise_row_is_refused(runbook):
    over_budget_record(runbook)
    r = run("check", str(runbook))
    assert r.returncode == 3 and "OVER BUDGET" in r.stdout


def test_check_refuses_a_budget_line_edited_up_after_a_raise(runbook):
    run("init", str(runbook), "--budget", "1")
    run_tty(["raise", str(runbook), "--to", "2", "--approved-by", "Approver"], "Approver")
    runbook.write_text(runbook.read_text(encoding="utf-8").replace("Budget: 2 rounds", "Budget: 9 rounds"),
                       encoding="utf-8")
    assert run("check", str(runbook)).returncode == 3


def test_check_accepts_a_proper_raise(runbook):
    run("init", str(runbook), "--budget", "1")
    run("add", str(runbook), "--kind", "code", "--label", "a")
    run_tty(["raise", str(runbook), "--to", "2", "--approved-by", "Approver"], "Approver")
    run("add", str(runbook), "--kind", "code", "--label", "b")
    assert run("check", str(runbook)).returncode == 0


def test_check_unreadable_record_is_not_ok(tmp_path):
    bad = tmp_path / "x.md"
    bad.write_text("# no budget section\n", encoding="utf-8")
    assert run("check", str(bad)).returncode == 2
    assert run("check", str(tmp_path / "missing.md")).returncode == 2


# --- gate: find the record, count, refuse at the budget ----------------------------------------------------

GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, env=GIT_ENV)


@pytest.fixture()
def repo(tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    git(work, "init", "-q", "-b", "main")
    (work / "a.txt").write_text("a\n")
    git(work, "add", "a.txt")
    git(work, "commit", "-q", "-m", "a")
    return work


def test_gate_with_no_record_counts_nothing_and_exits_0(repo):
    r = run("gate", "--repo", str(repo), "--base", "HEAD", "--label", "panel")
    assert r.returncode == 0 and "NO BUDGET RECORD" in r.stdout


def test_gate_discovers_the_changed_runbook_counts_and_refuses_at_the_budget(repo):
    rb = repo / "docs" / "plans" / "x-runbook.md"
    rb.parent.mkdir(parents=True)
    rb.write_text("# build\n", encoding="utf-8")
    run("init", str(rb), "--budget", "2")
    for k in (1, 2):
        r = run("gate", "--repo", str(repo), "--base", "HEAD", "--label", f"panel {k}")
        assert r.returncode == 0 and f"ROUND {k} OF 2" in r.stdout, r.stdout + r.stderr
    before = rb.read_text(encoding="utf-8")
    r = run("gate", "--repo", str(repo), "--base", "HEAD", "--label", "panel 3")
    assert r.returncode == 3 and "OVER BUDGET" in r.stdout  # positive control: refuses, counts nothing
    assert rb.read_text(encoding="utf-8") == before


def test_gate_uses_the_env_file_and_an_explicit_file(repo, tmp_path):
    rb = tmp_path / "elsewhere.md"
    rb.write_text("# b\n", encoding="utf-8")
    run("init", str(rb), "--budget", "1")
    r = subprocess.run([sys.executable, str(SCRIPT), "gate", "--repo", str(repo), "--label", "p"],
                       capture_output=True, text=True, env={**os.environ, "REVIEW_BUDGET_FILE": str(rb)})
    assert r.returncode == 0 and "ROUND 1 OF 1" in r.stdout
    assert run("gate", "--repo", str(repo), "--file", str(rb), "--label", "p").returncode == 3


def test_gate_with_two_candidate_records_fails_closed(repo):
    for n in ("a", "b"):
        f = repo / f"{n}.md"
        f.write_text("# x\n", encoding="utf-8")
        run("init", str(f), "--budget", "2")
    r = run("gate", "--repo", str(repo), "--base", "HEAD", "--label", "p")
    assert r.returncode == 2 and "set REVIEW_BUDGET_FILE=" in r.stderr and "--budget-file" in r.stderr


def test_check_refuses_the_budget_line_edited_up_with_no_raise_row(runbook):
    run("init", str(runbook), "--budget", "2")
    run("add", str(runbook), "--kind", "code", "--label", "a")
    runbook.write_text(runbook.read_text(encoding="utf-8").replace("Budget: 2 rounds", "Budget: 9 rounds"),
                       encoding="utf-8")
    r = run("check", str(runbook))
    assert r.returncode == 3 and "edited without a raise row" in r.stdout


def test_a_heading_with_trailing_space_is_still_a_record(repo):
    rb = repo / "r.md"
    rb.write_text("# build\n", encoding="utf-8")
    run("init", str(rb), "--budget", "1")
    rb.write_text(rb.read_text(encoding="utf-8").replace("## Review budget", "## Review budget  "), encoding="utf-8")
    assert "ROUND 1 OF 1" in run("gate", "--repo", str(repo), "--base", "HEAD", "--label", "p").stdout


def test_add_and_gate_refuse_a_budget_line_edited_up_with_no_raise_row_and_count_nothing(runbook):
    run("init", str(runbook), "--budget", "2")
    run("add", str(runbook), "--kind", "code", "--label", "a")
    runbook.write_text(runbook.read_text(encoding="utf-8").replace("Budget: 2 rounds", "Budget: 9 rounds"),
                       encoding="utf-8")
    before = runbook.read_text(encoding="utf-8")
    r = run("add", str(runbook), "--kind", "code", "--label", "b")
    assert r.returncode == 3 and "edited without a raise row" in r.stdout
    r = run("gate", "--file", str(runbook), "--label", "b")
    assert r.returncode == 3
    assert runbook.read_text(encoding="utf-8") == before  # nothing counted
    # positive control: the same record without the edit counts as before
    runbook.write_text(before.replace("Budget: 9 rounds", "Budget: 2 rounds"), encoding="utf-8")
    assert run("add", str(runbook), "--kind", "code", "--label", "b").returncode == 0


def test_dropped_round_rows_that_leave_a_gap_are_refused_by_the_count(runbook):
    run("init", str(runbook), "--budget", "4")
    for label in "abc":
        run("add", str(runbook), "--kind", "code", "--label", label)
    runbook.write_text("\n".join(l for l in runbook.read_text(encoding="utf-8").splitlines()
                                 if not l.startswith("| 2 |")) + "\n", encoding="utf-8")
    assert run("add", str(runbook), "--kind", "code", "--label", "d").returncode == 2  # 1,3 is not 1..n


# --- discovery: only new-format records, only what this branch changed since its merge base -----------------

def old_record(path: Path, budget: int, used: int) -> None:
    """An old-format record: a budget section with no 'Initial budget:' line (many sit on main)."""
    rows = "".join(f"| {k} | 2026-01-15 10:00 | code | r{k} |\n" for k in range(1, used + 1))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# old\n\n## Review budget\n\nBudget: {budget} rounds\n\n| # | When (UTC) | Kind | What |\n"
                    f"|---|---|---|---|\n{rows}", encoding="utf-8")


def commit_all(repo, msg):
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", msg)


def branch_off(repo):
    """origin/main = the current commit; work continues on a feature branch."""
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(repo, "checkout", "-q", "-b", "feature")


def gate_default_base(repo, cwd=None):
    return subprocess.run([sys.executable, str(SCRIPT), "gate", "--repo", str(repo), "--label", "p"],
                          capture_output=True, text=True, cwd=str(cwd or repo))


@pytest.mark.parametrize("used", [8, 3])
def test_a_touched_old_runbook_is_never_counted_or_refused(repo, used):
    old = repo / "docs" / "plans" / "old-runbook.md"
    old_record(old, 8, used)
    commit_all(repo, "old")
    branch_off(repo)
    old.write_text(old.read_text(encoding="utf-8") + "\nedited on the branch\n", encoding="utf-8")
    before = old.read_text(encoding="utf-8")
    r = gate_default_base(repo)
    assert r.returncode == 0 and "NO BUDGET RECORD" in r.stdout, r.stdout + r.stderr
    assert old.read_text(encoding="utf-8") == before


def test_two_touched_old_runbooks_do_not_fail_the_launch(repo):
    olds = [repo / "docs" / "plans" / f"old{n}.md" for n in (1, 2)]
    for o in olds:
        old_record(o, 4, 1)
    commit_all(repo, "old")
    branch_off(repo)
    for o in olds:
        o.write_text(o.read_text(encoding="utf-8") + "\nedit\n", encoding="utf-8")
    r = gate_default_base(repo)
    assert r.returncode == 0 and "NO BUDGET RECORD" in r.stdout, r.stdout + r.stderr


def test_a_new_record_is_used_next_to_a_touched_old_runbook(repo):
    old = repo / "docs" / "plans" / "old.md"
    old_record(old, 4, 4)
    commit_all(repo, "old")
    branch_off(repo)
    old.write_text(old.read_text(encoding="utf-8") + "\nedit\n", encoding="utf-8")
    old_before = old.read_text(encoding="utf-8")
    new = repo / "docs" / "plans" / "new-runbook.md"
    new.write_text("# new\n", encoding="utf-8")
    run("init", str(new), "--budget", "2")
    r = gate_default_base(repo)
    assert r.returncode == 0 and "ROUND 1 OF 2" in r.stdout, r.stdout + r.stderr  # positive control: new record counted
    assert old.read_text(encoding="utf-8") == old_before


def test_a_branch_behind_main_ignores_what_main_changed_later(repo):
    rec = repo / "docs" / "plans" / "other-build.md"
    rec.parent.mkdir(parents=True)
    rec.write_text("# other\n", encoding="utf-8")
    run("init", str(rec), "--budget", "2")
    commit_all(repo, "record")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(repo, "checkout", "-q", "-b", "feature")  # branch point
    git(repo, "checkout", "-q", "main")
    run("add", str(rec), "--kind", "code", "--label", "main's own round")
    commit_all(repo, "main moves on")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(repo, "checkout", "-q", "feature")  # the branch is now behind origin/main
    sub = repo / "docs"
    r = gate_default_base(repo, cwd=sub)
    assert r.returncode == 0 and "NO BUDGET RECORD" in r.stdout, r.stdout + r.stderr
    assert "main's own round" not in rec.read_text(encoding="utf-8")  # nothing was written into main's record


# --- the Budget line is read leniently; the file keeps its line endings; the refusal message -----------------

def test_a_hand_edited_budget_line_with_extra_spaces_or_lowercase_still_reads(runbook):
    run("init", str(runbook), "--budget", "6")
    text = runbook.read_text(encoding="utf-8").replace("Budget: 6 rounds", "budget:   6 rounds", 1)
    runbook.write_text(text, encoding="utf-8")
    r = run("add", str(runbook), "--kind", "code", "--label", "a")
    assert r.returncode == 0 and "ROUND 1 OF 6" in r.stdout, r.stdout + r.stderr


def test_add_keeps_crlf_line_endings(runbook):
    run("init", str(runbook), "--budget", "3")
    runbook.write_bytes(runbook.read_bytes().replace(b"\n", b"\r\n"))
    assert run("add", str(runbook), "--kind", "code", "--label", "a").returncode == 0
    raw = runbook.read_bytes()
    assert b"\r\n" in raw and raw.count(b"\n") == raw.count(b"\r\n")  # every line still CRLF
    lf = runbook.parent / "lf.md"
    lf.write_text("# x\n", encoding="utf-8")
    run("init", str(lf), "--budget", "3")
    run("add", str(lf), "--kind", "code", "--label", "a")
    assert b"\r" not in lf.read_bytes()  # positive control: an LF file stays LF


def test_the_over_budget_message_says_what_to_do(runbook):
    run("init", str(runbook), "--budget", "1")
    run("add", str(runbook), "--kind", "code", "--label", "a")
    r = run("add", str(runbook), "--kind", "code", "--label", "b")
    assert r.returncode == 3
    assert "Stop reviewing" in r.stdout and "send to the wrong party" in r.stdout and "raise <file> --to <n>" in r.stdout


# --- the rule: a record is a file this branch ADDED (or has untracked) with an "Initial budget:" line ---------

def spent_record(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("# build\n", encoding="utf-8")
    run("init", str(path), "--budget", "1")
    run("add", str(path), "--kind", "code", "--label", "r")


def test_case1_a_shallow_clone_has_no_merge_base_and_launches_as_on_main(tmp_path):
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    (origin / "a.txt").write_text("a\n")
    spent_record(origin / "docs" / "plans" / "mainrec.md")
    commit_all(origin, "main")
    git(origin, "checkout", "-q", "-b", "feat")
    (origin / "b.txt").write_text("b\n")
    commit_all(origin, "feat")
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", "--depth", "1", "--branch", "feat", f"file://{origin}", str(clone)],
                   check=True, capture_output=True, env=GIT_ENV)
    git(clone, "fetch", "-q", "--depth", "1", "origin", "main")
    git(clone, "update-ref", "refs/remotes/origin/main", "FETCH_HEAD")
    assert subprocess.run(["git", "-C", str(clone), "merge-base", "origin/main", "HEAD"],
                          capture_output=True).returncode != 0  # the premise: no merge base
    r = gate_default_base(clone)
    assert r.returncode == 0 and "NO BUDGET RECORD" in r.stdout, r.stdout + r.stderr


def test_case2_no_origin_main_at_all_a_tracked_spent_record_is_not_counted(repo):
    rec = repo / "docs" / "plans" / "spent.md"
    spent_record(rec)
    commit_all(repo, "record")
    before = rec.read_text(encoding="utf-8")
    r = gate_default_base(repo)
    assert r.returncode == 0 and "NO BUDGET RECORD" in r.stdout, r.stdout + r.stderr
    assert rec.read_text(encoding="utf-8") == before


def test_case3_a_renamed_main_record_is_not_counted(repo):
    rec = repo / "docs" / "plans" / "mainrec.md"
    spent_record(rec)
    commit_all(repo, "main record")
    branch_off(repo)
    git(repo, "mv", "docs/plans/mainrec.md", "docs/plans/moved.md")
    commit_all(repo, "move")
    moved = repo / "docs" / "plans" / "moved.md"
    before = moved.read_text(encoding="utf-8")
    r = gate_default_base(repo)
    assert r.returncode == 0 and "NO BUDGET RECORD" in r.stdout, r.stdout + r.stderr
    assert moved.read_text(encoding="utf-8") == before


def test_case4_control_a_record_the_branch_added_is_counted_and_refuses_when_spent(repo):
    branch_off(repo)
    rec = repo / "docs" / "plans" / "mine.md"
    rec.parent.mkdir(parents=True)
    rec.write_text("# mine\n", encoding="utf-8")
    run("init", str(rec), "--budget", "1")
    commit_all(repo, "add record")
    r = gate_default_base(repo)
    assert r.returncode == 0 and "ROUND 1 OF 1" in r.stdout, r.stdout + r.stderr
    commit_all(repo, "round")
    r = gate_default_base(repo)
    assert r.returncode == 3 and "OVER BUDGET" in r.stdout


def test_case5_control_an_untracked_new_record_is_counted(repo):
    branch_off(repo)
    rec = repo / "docs" / "plans" / "fresh.md"
    rec.parent.mkdir(parents=True)
    rec.write_text("# fresh\n", encoding="utf-8")
    run("init", str(rec), "--budget", "2")
    r = gate_default_base(repo)
    assert r.returncode == 0 and "ROUND 1 OF 2" in r.stdout, r.stdout + r.stderr
