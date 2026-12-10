#!/usr/bin/env python3
"""Count review rounds against a build's review budget, in the build's runbook.

The count lives in a "## Review budget" section of the runbook (a Markdown file), so the user can
read it and it survives a compaction. Commands:

  review_budget.py init   <runbook> --budget N           add the section (once)
  review_budget.py add    <runbook> --kind K --label T    count one round BEFORE you run it
  review_budget.py raise  <runbook> --to M --approved-by NAME   (NAME is typed at a terminal; the raise is a row)
  review_budget.py status <runbook>
  review_budget.py check  <runbook>                              read-only: refuse a record that does not add up
  review_budget.py gate   --repo R [--base B] [--file F] --kind K --label T
                                                                 find the runbook, then count one round

`gate` is what the review-swarm launchers call: it finds the record (--file, $REVIEW_BUDGET_FILE, or the one
Markdown file with a "## Review budget" section that the branch changed against --base) and counts a round.
No record found: prints NO BUDGET RECORD and exits 0 (a standalone swarm with no build).

A round is counted only when the record is consistent: a Budget line above the initial budget with no raise
row, or a round number missing from the table, is refused (exit 3 or 2) before anything is counted.

A raise is a row in the runbook ("from N to M, approved by NAME") that the user can read. `raise` asks for the
approver's name at a terminal (stdin must be a TTY) as a convenience. This is a count the agent keeps, not a
lock: it stops a run that has lost count, and it does not stop anyone who edits the file.

Exit codes: 0 ok; 2 usage or parse error (never read it as room left); 3 over budget (the round was
NOT counted and must not run; also a record whose budget was edited without a raise row).
See review-swarm SKILL.md, "Review budget".
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

HEADING = "## Review budget"
KINDS = ("plan", "code", "fix-check", "confirm", "pr-head", "other")
BUDGET_RE = re.compile(r"^Budget:\s*(\d+)\s*rounds?\b", re.I)
INITIAL_RE = re.compile(r"^Initial budget:\s*(\d+)\s*rounds?\b", re.I)
ROW_RE = re.compile(r"^\|\s*(\d+)\s*\|")
ANY_ROW_RE = re.compile(r"^\s*\|")
# The only rows that carry no round number: the header, the separator, and a raise row.
OTHER_ROW_RE = re.compile(r"^\|\s*(#|-|:?-{3,}:?)\s*\|")
MAX_BUDGET = 50
RAISE_RE = re.compile(r"^\|\s*-\s*\|[^|]*\|\s*raise\s*\|\s*from (\d+) to (\d+), approved by (.+?)\s*\|\s*$")


class BudgetError(Exception):
    """A usage or parse problem: exit 2."""


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M")


def clean(text: str) -> str:
    text = " ".join(text.split()).replace("|", "/")
    if not text:
        raise BudgetError("the text is empty")
    return text


def read_lines(path: Path) -> list[str]:
    if not path.is_file():
        raise BudgetError(f"no such runbook: {path}")
    return path.read_text(encoding="utf-8").splitlines()


def write_lines(path: Path, lines: list[str]) -> None:
    try:
        eol = "\r\n" if b"\r\n" in path.read_bytes() else "\n"  # keep the file's own line endings
    except OSError:
        eol = "\n"
    data = eol.join(lines) + eol
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".review-budget-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def find_section(lines: list[str]) -> tuple[int, int] | None:
    """Return (start, end) of the section, end exclusive. Two sections is a parse error."""
    starts = [i for i, line in enumerate(lines) if line.rstrip() == HEADING]
    if not starts:
        return None
    if len(starts) > 1:
        raise BudgetError(f"the runbook has {len(starts)} '{HEADING}' sections; keep one")
    start = starts[0]
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if lines[i].startswith("## ") or lines[i].startswith("# "):
            end = i
            break
    return start, end


def parse(lines: list[str]) -> tuple[int, int, int, int, int]:
    """Return (start, end, budget, used, last_row_index). Fails closed on anything odd."""
    found = find_section(lines)
    if found is None:
        raise BudgetError(f"no '{HEADING}' section; run init first")
    start, end = found
    budgets = [(i, BUDGET_RE.match(lines[i])) for i in range(start + 1, end)]
    budgets = [(i, m) for i, m in budgets if m]
    if len(budgets) != 1:
        raise BudgetError(f"expected one 'Budget: N rounds' line in the section, found {len(budgets)}")
    budget = int(budgets[0][1].group(1))
    if not 1 <= budget <= MAX_BUDGET:
        raise BudgetError(f"budget {budget} is outside 1..{MAX_BUDGET}")
    numbers = []
    last_row = -1
    for i in range(start + 1, end):
        if ANY_ROW_RE.match(lines[i]):
            last_row = i
            row = lines[i].strip()
            m = ROW_RE.match(row)
            if m:
                numbers.append(int(m.group(1)))
            elif not OTHER_ROW_RE.match(row):
                raise BudgetError(f"unrecognised table row (line {i + 1}): {row[:60]!r}; "
                                  "a round row starts '| <number> |'")
    if last_row == -1:
        raise BudgetError("the section has no table; run init again in a clean section")
    if numbers != list(range(1, len(numbers) + 1)):
        raise BudgetError(f"round numbers are not 1..n in order: {numbers}")
    return start, end, budget, len(numbers), last_row


def cmd_init(path: Path, budget: int) -> int:
    if not 1 <= budget <= MAX_BUDGET:
        raise BudgetError(f"--budget must be 1..{MAX_BUDGET}")
    lines = read_lines(path)
    if find_section(lines) is not None:
        _, _, current, used, _ = parse(lines)
        if current != budget:
            raise BudgetError(f"budget is already {current}; raising it needs approval (use raise)")
        print(f"BUDGET {current} (already set, {used} used)")
        return 0
    while lines and not lines[-1].strip():
        lines.pop()
    lines += ["", HEADING, "", f"Budget: {budget} rounds", f"Initial budget: {budget} rounds", "",
              "| # | When (UTC) | Kind | What |", "|---|---|---|---|"]
    write_lines(path, lines)
    print(f"BUDGET {budget} (set)")
    return 0


def cmd_add(path: Path, kind: str, label: str) -> int:
    label = clean(label)
    lines = read_lines(path)
    _, _, budget, used, last_row = parse(lines)
    why = inconsistency(lines)
    if why:
        print(f"OVER BUDGET RECORD: {why} Nothing was counted; do not run this round.")
        return 3
    if used >= budget:
        print(f"OVER BUDGET: {used} of {budget} rounds used. Do not run this round. Stop reviewing. Fix only defects "
              "that send to the wrong party, leak data, or write wrong data; list the rest as follow-ups; or ask the "
              "user to raise it: review_budget.py raise <file> --to <n> --approved-by <name>")
        return 3
    lines.insert(last_row + 1, f"| {used + 1} | {now()} | {kind} | {label} |")
    write_lines(path, lines)
    print(f"ROUND {used + 1} OF {budget}")
    return 0


def confirm_at_terminal(approved_by: str) -> None:
    """A raise is the approver's decision: they type the approver's name at a terminal. An agent session
    has no TTY on stdin, so it cannot answer for them."""
    if not sys.stdin.isatty():
        raise BudgetError("a budget raise needs the approver at a terminal (stdin is not a TTY). Do not raise it as an agent: give the user the command to run themselves.")
    print(f"Raising the review budget. Type the approver's name ({approved_by}) to confirm: ", end="", flush=True)
    typed = " ".join(sys.stdin.readline().split())
    if typed.lower() != approved_by.lower():
        raise BudgetError("the typed name does not match --approved-by; nothing changed")


def cmd_raise(path: Path, to: int, approved_by: str) -> int:
    approved_by = clean(approved_by)
    lines = read_lines(path)
    start, end, budget, used, last_row = parse(lines)
    if not budget < to <= MAX_BUDGET:
        raise BudgetError(f"--to must be above the current budget {budget} and at most {MAX_BUDGET}")
    confirm_at_terminal(approved_by)
    for i in range(start + 1, end):
        if BUDGET_RE.match(lines[i]):
            lines[i] = BUDGET_RE.sub(f"Budget: {to} rounds", lines[i], count=1)
    lines.insert(last_row + 1, f"| - | {now()} | raise | from {budget} to {to}, approved by {approved_by} |")
    write_lines(path, lines)
    print(f"BUDGET {to} (raised from {budget}, {used} used)")
    return 0


def inconsistency(lines: list[str]) -> str | None:
    """Why this record does not add up (a Budget line edited up with no raise row, a malformed raise row), or None.
    Round rows that are missing or out of order are refused by parse."""
    start, end, budget, _, _ = parse(lines)
    raises = [RAISE_RE.match(lines[i].strip()) for i in range(start + 1, end)
              if re.match(r"^\|\s*-\s*\|", lines[i].strip())]
    if any(m is None for m in raises):
        return "a raise row is malformed; a raise reads 'from N to M, approved by NAME'."
    steps = [(int(m.group(1)), int(m.group(2))) for m in raises]
    initial = [int(m.group(1)) for i in range(start + 1, end) if (m := INITIAL_RE.match(lines[i]))]
    first = steps[0][0] if steps else budget
    if initial and first != initial[0]:
        return (f"the record started at {initial[0]} rounds but "
                f"{'the first raise starts from ' + str(first) if steps else 'the budget line says ' + str(budget)}; "
                "the budget was edited without a raise row.")
    if steps and (any(steps[i][1] != steps[i + 1][0] for i in range(len(steps) - 1)) or steps[-1][1] != budget):
        return f"the raise rows do not lead to the budget line ({budget}); the budget was edited without a raise row."
    return None


def cmd_check(path: Path) -> int:
    """Read-only. A record that does not add up, or has more rounds than budget, exits 3."""
    lines = read_lines(path)
    _, _, budget, used, _ = parse(lines)
    why = inconsistency(lines)
    if why:
        print(f"OVER BUDGET RECORD: {why}")
        return 3
    if used > budget:
        print(f"OVER BUDGET: {used} rounds recorded against a budget of {budget}, with no raise row for them.")
        return 3
    print(f"OK: {used} of {budget} rounds used")
    return 0


def git_lines(repo: Path, *args: str) -> list[str]:
    try:
        out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError) as exc:
        raise BudgetError(f"git {' '.join(args)} failed in {repo}: {exc}") from exc
    return [line for line in out.splitlines() if line]


def discover(repo: Path, base: str | None, explicit: str | None) -> Path | None:
    """The budget record for this build: --file, $REVIEW_BUDGET_FILE, else the one Markdown file with an
    "Initial budget:" line that this branch added (or has untracked). None when there is none, or when
    there is no merge base to tell what the branch added (a shallow clone, no origin/main)."""
    given = explicit or os.environ.get("REVIEW_BUDGET_FILE")
    if given:
        return Path(given)
    try:
        mb = subprocess.run(["git", "-C", str(repo), "merge-base", base or "origin/main", "HEAD"],
                            capture_output=True, text=True, check=True).stdout.strip()
        names = set(git_lines(repo, "diff", "--name-only", "-M", "--diff-filter=A", mb)) \
            | set(git_lines(repo, "ls-files", "--others", "--exclude-standard"))
    except (OSError, subprocess.CalledProcessError, BudgetError):
        return None
    found = []
    for name in sorted(n for n in names if n.endswith(".md")):
        try:
            text = (repo / name).read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        if HEADING in [x.rstrip() for x in text] and any(INITIAL_RE.match(x) for x in text):
            found.append(repo / name)
    if len(found) > 1:
        raise BudgetError("more than one new file has a '## Review budget' section ("
                          + ", ".join(str(f.relative_to(repo)) for f in found)
                          + "); set REVIEW_BUDGET_FILE=<one of them> (or quick_swarm.py --budget-file)")
    return found[0] if found else None


def cmd_gate(repo: Path, base: str | None, explicit: str | None, kind: str, label: str) -> int:
    path = discover(repo, base, explicit)
    if path is None:
        print("NO BUDGET RECORD (no runbook this branch added with an 'Initial budget:' line, or no merge base; this round is not counted)")
        return 0
    print(f"BUDGET FILE {path}")
    return cmd_add(path, kind, label)


def cmd_status(path: Path) -> int:
    _, _, budget, used, _ = parse(read_lines(path))
    print(f"USED {used} OF {budget} (REMAINING {budget - used})")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Count review rounds against a review budget.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("init")
    p.add_argument("runbook", type=Path)
    p.add_argument("--budget", type=int, required=True)
    p = sub.add_parser("add")
    p.add_argument("runbook", type=Path)
    p.add_argument("--kind", choices=KINDS, required=True)
    p.add_argument("--label", required=True)
    p = sub.add_parser("raise")
    p.add_argument("runbook", type=Path)
    p.add_argument("--to", type=int, required=True)
    p.add_argument("--approved-by", required=True)
    p = sub.add_parser("status")
    p.add_argument("runbook", type=Path)
    p = sub.add_parser("check")
    p.add_argument("runbook", type=Path)
    p = sub.add_parser("gate")
    p.add_argument("--repo", type=Path, default=Path("."))
    p.add_argument("--base")
    p.add_argument("--file")
    p.add_argument("--kind", choices=KINDS, default="code")
    p.add_argument("--label", required=True)
    args = parser.parse_args(argv)
    try:
        if args.cmd == "init":
            return cmd_init(args.runbook, args.budget)
        if args.cmd == "add":
            return cmd_add(args.runbook, args.kind, args.label)
        if args.cmd == "raise":
            return cmd_raise(args.runbook, args.to, args.approved_by)
        if args.cmd == "check":
            return cmd_check(args.runbook)
        if args.cmd == "gate":
            return cmd_gate(args.repo, args.base, args.file, args.kind, args.label)
        return cmd_status(args.runbook)
    except (BudgetError, UnicodeDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"error: cannot read or write {getattr(args, 'runbook', None)}: {exc}; run status to see what was counted",
              file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
