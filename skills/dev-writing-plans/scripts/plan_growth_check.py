#!/usr/bin/env python3
"""Has a plan grown past what the owner's go covered? Read-only.

  plan_growth_check.py <plan.md> --first-draft-tasks N [--baseline <first-draft.md>] [--rounds M]

N is the task count the go named (the go-request table's "go = build N tasks"), or the first draft's count
when no go named one. The plan's tasks are its `### Task <n>` headings. With --baseline (a copy of the first
draft), it also compares the new flags (`--word`), scripts (`*.py`, `*.sh`, `*.js`...) and dependencies
(`pip install x`, `npm install x`, `uv add x`...) the plan names. Without --baseline only the task count is
compared, and it says so.

Exit: 0 the plan did not grow (nothing to ask); 3 it grew: prints the new go line to show the owner;
2 usage error or an unreadable plan (never read it as "did not grow").
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

TASK_RE = re.compile(r"^#{2,4}\s+Task\s+(\d+)\b", re.M)
FLAG_RE = re.compile(r"(?<![\w-])--[A-Za-z][\w-]*")
SCRIPT_RE = re.compile(r"[\w./-]*[\w-]\.(?:py|sh|bash|js|cjs|mjs|ts)\b")
DEP_RE = re.compile(r"\b(?:pip3? install|uv add|uv pip install|poetry add|npm (?:i|install)|yarn add|pnpm add|cargo add|go get)\b([^\n`]*)")


def read(path: str) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        print(f"plan_growth_check: cannot read {path}: {exc}", file=sys.stderr)
        raise SystemExit(2)


def tasks(text: str) -> set[int]:
    return {int(n) for n in TASK_RE.findall(text)}


def surface(text: str) -> dict[str, set[str]]:
    deps: set[str] = set()
    for tail in DEP_RE.findall(text):
        deps.update(w.strip(".,;:()") for w in tail.split() if not w.startswith("-") and w.strip(".,;:()"))
    return {"flags": set(FLAG_RE.findall(text)), "scripts": set(SCRIPT_RE.findall(text)), "dependencies": deps}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("plan")
    ap.add_argument("--first-draft-tasks", type=int, required=True)
    ap.add_argument("--baseline")
    ap.add_argument("--rounds", type=int)
    a = ap.parse_args(argv)
    if a.first_draft_tasks < 0:
        print("plan_growth_check: --first-draft-tasks must be 0 or more", file=sys.stderr)
        return 2
    text = read(a.plan)
    now = len(tasks(text))
    if now == 0:
        print(f"plan_growth_check: no '### Task <n>' heading found in {a.plan}; not a plan this script can count",
              file=sys.stderr)
        return 2
    new: dict[str, list[str]] = {}
    note = " (no --baseline: new flags, scripts and dependencies were not compared)"
    if a.baseline:
        before, after = surface(read(a.baseline)), surface(text)
        new = {k: sorted(after[k] - before[k]) for k in after if after[k] - before[k]}
        note = ""
    grew_tasks = now > a.first_draft_tasks
    if not grew_tasks and not new:
        print(f"OK: {now} tasks, first draft {a.first_draft_tasks}; nothing new{note}")
        return 0
    parts = []
    if grew_tasks:
        parts.append(f"tasks {a.first_draft_tasks} -> {now} (+{now - a.first_draft_tasks})")
    parts += [f"new {k}: {', '.join(v)}" for k, v in new.items()]
    rounds = f", up to {a.rounds} review rounds" if a.rounds else ""
    print(f"GREW: {'; '.join(parts)}{note}")
    print(f'Go line: go = build {now} tasks (was {a.first_draft_tasks}){rounds}; the added scope is: '
          f'{"; ".join(parts)}')
    return 3


if __name__ == "__main__":
    sys.exit(main())
