---
name: dev-writing-plans
description: "Turn a spec into a granular, dependency-ordered implementation plan with a file-structure map, right-sized tasks, verification criteria, risk/rollback flags, and checkpoints - then harden it with a review-swarm-until-consensus loop before any build. Triggers on: write plan, write a plan, implementation plan, build plan, plan this out."
argument-hint: "[spec file path or feature description]"
---

# dev-writing-plans: Spec -> Implementation Plan

Takes a spec (from `dev-brainstorming` or provided directly) and produces a granular, ordered implementation plan that `dev-quick-build` or `dev-auto-build` can run - hardened by a review-swarm-until-consensus loop so the plan is sound before a line of code is written.

> **Credit.** The task-template shape, the "Task Right-Sizing" rubric, and the file-structure-before-decomposition step in this skill are structurally derived from Jesse Vincent's [superpowers](https://github.com/obra/superpowers) `superpowers:writing-plans` skill (MIT licensed). See [THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md) for the full notice.

## When to use and inputs

Use it after `dev-brainstorming` produces a spec, or when the user has a clear idea and needs a step-by-step plan before any non-trivial implementation (3+ files, a new service, cross-project work). The input is a spec file, an inline description, existing code to extend, or, for UI work, a locked design artefact (an interactive mockup URL: carry it into the plan and every task that implements it). If no spec exists and the work is architectural, offer `dev-brainstorming` first.

## Workflow

### Step 1: Understand the full picture

1. **Read the spec** completely, if one exists.
2. **Find any existing cross-repo or organization-wide standard first.** Before designing or planning a rule that applies across teams or repos (a time zone, a naming scheme, a currency, a house standard), search for one already decided: merged PRs, design docs, decision records, and project notes. Build on what exists and plan only its gaps; never write a competing plan. Also read any linked tracking task's comments and named branches: an earlier session may already have planned the same work.
3. **Survey the codebase** - existing patterns and conventions, files to modify vs create, test patterns in use, the CI/CD + deploy process, related code that might be affected.
   - **A plan from an older recommendations doc: survey `origin/main` for each item first.** Later PRs may already have shipped it. Plan only what is still open.
4. **Check dependencies** - prerequisites, other PRs in flight, blocked tickets in your issue tracker.
   - **Probe the constraints the plan will depend on, live and read-only.** When a task grants a role, creates a resource that another service must write to, or works as another OS or cloud account, check now: the org policy constraints that apply, the security-posture docs for that system, and whether this session can reach each account (`sudo -n -l`, an IAM read). Record each result in the plan's Prerequisites. A risk the plan names but never probes becomes a stop in the build.
5. **Identify the critical path** - the minimum sequence that gets something working end to end.

### Step 2: File structure (define BEFORE decomposing)

Lay out the concrete file/module structure the plan will build, mapped to the spec's architecture. This turns an abstract design into named files and catches structural problems before they become task churn.

- **List every file** the plan touches, marked create / modify, with a one-line purpose each.
- **Reuse check on every "create".** For each file/module marked *create*, add a `Reuses: <existing component + path>` (valid only if you actually grepped the codebase and it fits) or `New: <one line on why nothing existing fits>`. A reuse claim from memory is not evidence - grep it. This is where a duplicate helper/component gets caught, before it is built.
- **Place new modules** deliberately: which directory, following the project's existing layout and naming. Do not invent a new structure where the project has a pattern.
- **Name the boundaries** - which unit owns which responsibility, and the interfaces between them. If a file would grow too large or take on two jobs, split it here, in the plan, not mid-build.
- **New cloud resources: exact name and location.** List each new cloud resource the plan creates with its exact name and its region or location, checked against your project's naming conventions (co-locate with what it talks to, measured live). Names of many cloud resources cannot be changed later. `dev-auto-build` signs these off from the plan before its build loop, so a missing location here becomes a question there.
- **Note shared/edited surfaces** - config, schema, routing, types - so their tasks can be ordered first and flagged for risk.
- **Find every producer and consumer of a changed artefact.** When the plan changes something that is fetched, staged, cached, reported or put in a prompt (a file, a token, a path, a payload key), grep the repo for every place that writes or reads it - installers, cron wrappers, second code paths (a resume or wake prompt beside the spawn prompt), list and report tools, test fixtures - and put each one in the file list. Do not stop at the first module that obviously changes. A rule that many skills write out themselves is such an artefact: count its callers by reading each file's text, not by matching skill names.
- **Before you call a route's check a gap, trace a real caller.** A backend check that looks too strict may never trip. Grep the frontend hooks and any other callers, and confirm that one reaches the route with the input that fails.

Record this as a "File Structure" section in the plan.

### Step 3: Decompose into right-sized tasks

Break the work into tasks, ordered by dependency, grouped by layer not feature (foundations - data model, API - before features on top). Make verification (tests, smoke checks, integration) explicit tasks, not afterthoughts.

**Plan the simplest thing that meets the spec.** The spec is the scope ceiling, not a launchpad: pick the fewest tasks and files that deliver it, and YAGNI anything the spec did not ask for - no speculative abstractions, no "we might also want" features, no hardening for a case the spec excludes. A plan is easier to overbuild than code, because adding a task costs a line here and a build session later. If a genuinely useful idea is out of scope, it goes in the plan's Non-goals section, not its Task List.

**In a skill a person runs, simplify the steps that decide alone first.** Mark every step that decides or acts without the person confirming it (an automatic match, a silent clear, a tag added by itself) and check whether "show it and ask" does the job. When a build changes owner, list every gate the old owner held (a review, a sign-off) as an open decision to keep, move or drop; never leave one as a hidden default, and draft (do not send) a note to the old owner for any gate dropped.

**Task right-sizing** - the rubric every task must pass:

- **One testable result.** After the task, you can verify it works. If you cannot state its verification in one line, it is not one task.
- **One focused session** (~30 minutes of AI work). Bigger = split it.
- **A coherent file set** - the files from Step 2 that change together for one reason.
- **Too big** ("build the API", "add auth") is a project, not a task - decompose it.
- **Too small** (a one-line config change) does not get its own task - fold it into the neighbour it serves.

For each task:

```markdown
### Task {N}: {Title}
**Goal**: {what this achieves - one sentence}
**Files**: {create/modify, from the Step 2 structure}
**Depends on**: {task numbers, or "None"}
**Approach**:
- {step-by-step; specific patterns to follow; reference existing code}
**Verification**:
- {how to confirm it's done: exact test commands, curl calls, or checks}
**Estimated effort**: {S/M/L}
```

### Step 4: Risks and checkpoints

1. **Checkpoint tasks** after every 3-5 tasks or at a milestone - an explicit task that pauses and verifies everything still works together.
2. **Risk flags** (`**Risk**:` field) on any task that touches shared infrastructure, changes a schema or an API contract, or affects other projects - what could go wrong and how to mitigate it.
3. **Rollback notes** for destructive or hard-to-reverse tasks.
4. **Payoff and code budget** when the spec exists to cut cost (money, tokens or spend): the expected saving, the measure that proves it (what runs, on what, and the pass mark), and a code budget counted as the lines the branch adds to code and test files (`git diff --numstat origin/<default>...HEAD`, docs not counted). Put the measure before any further build round. Add a checkpoint after each measure and at each phase end, written as `**STOP on a miss**: over budget or below the pass mark = escalate; do not start the next task until the user gives a go and a new budget`. `dev-auto-build` treats that miss as an escalation. A cost-saving build whose code costs more than it saves is a net loss; see `dev-quick-build`'s scope gate.

### Step 5: Write the plan document

Create `docs/plans/YYYY-MM-DD-<descriptive-name>-plan.md`. **Confirm today's date from the environment first** (the `currentDate` context line, or `date +%F`); never infer it or copy a date from an example; use ISO `YYYY-MM-DD`. (This date discipline does not travel to subagents - restate it in any delegating prompt.) For child projects, use the same path relative to the child root. Create `docs/plans/` if needed. Copy any linked spec's tracking header if present.

```markdown
# {Project/Feature Name} - Implementation Plan

**Date**: {ISO YYYY-MM-DD, confirmed from the environment}  |  **Spec**: {link, if one exists}  |  **Target project**: {directory/repo}
**Design reference**: {locked design artefact URL, if any: reference it, don't re-describe it}
**Estimated total effort**: {S/M/L/XL}  |  **Tasks**: {count}  |  **Checkpoints**: {count}

## Prerequisites
- {what must be true before starting}

## File Structure
- {create/modify file list from Step 2, with one-line purposes}

## Non-goals / Out of scope
- {what this plan explicitly does NOT do - carried from the spec's Out of Scope, plus anything reviewers or scouting raised that is deliberately deferred. This is the fence the build holds to: an item here is a Follow-up, never a task that quietly reappears.}

## Decisions
- Spec decisions: {their IDs or summaries - never duplicate full blocks}
{any new plan-time decisions}

## Task List
### Task 1: {Title}
...
### Checkpoint A: {verify milestone}
...

## Execution Notes
- {git strategy: branch name, commit cadence; deploy line from the go table; who to notify}

## Definition of Done
- {all task verifications pass; integration tests pass; deployed if applicable; manual checks}
```

### Step 6: Review until no must-fix defect is left

The plan is ready when the review panel finds no must-fix defect in it. The exit is no defects, not reviewers
running out of ideas (a fresh model always finds one more thing to add).

1. **Track each round against the budget (max 3 rounds)** in `<plan>-review-budget.md` beside the plan, not in the plan the legs read (`review-swarm`'s `review_budget.py init <file> --budget 3` when present). Run `review-swarm` in `plan` mode on the plan. Ask it: is the decomposition sound and ordered, any task mis-sized, the file structure right, any risk or dependency missing, anything unbuildable as written, does each "create" entry's Reuse check hold against the real repo (an unverified claim is a must-fix), and what goes beyond the spec (`simplify`). Pass the spec's goal and Non-goals as THE ASK and NON-GOALS.
2. **Fold must-fix defects into the plan** (critical or high, or medium flagged by 2 or more legs) and apply `simplify` items; the rest is one line under Non-goals or Follow-ups. A reviewer enhancement (an extra feature, a speculative abstraction) never becomes a task. Fix the plan, do not argue in chat.
3. **Re-run and repeat on your own**, without asking the user whether to continue. The loop ends at no must-fix defect, at the budget (3 rounds, a confirming pass included), or when two reviewers disagree irreconcilably on a real design point: then surface it (offer `review-debate`). A finding rejected twice in a row is escalated by name and recorded as a dated ruling in the Review History. An unavailable reviewer does not block the others; say which legs ran.
4. Record the review history (legs run, what changed each cycle) and the **first draft's task count** in the plan.

### Step 7: Hand off with no plan approval

The plan is not signed off separately: the go table from `dev-brainstorming` already covered it. When Step 6 is clean, run the growth check and post a short summary (what gets built, task count and effort, critical path, any risk worth naming, the deploy line from the go table):

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/plan_growth_check.py" <plan> --first-draft-tasks N --baseline <first-draft copy> --rounds M
```

N is the task count the go named, or the first draft's when it named none. Keep a copy of the first draft (`cp <plan> <plan>.first-draft` before the first review) for `--baseline`.

- **Exit 0:** hand straight off, no question: `dev-auto-build` for a plan-driven or multi-phase build (pass the deploy line from the go table), `dev-quick-build` for a small single-session feature.
- **Exit 3 (the plan grew):** show the go line it prints as a new go table (`go-request`; the added tasks, flags, scripts, and dependencies on their own rows) and wait. This is the one re-ask a plan has.
- **No go table exists in this run** (the plan was asked for directly): show the same table once, before the hand-off, as this run's single go.

If handing off to a separate parallel session, ask the user first before starting the new session, and pass the plan and deploy line in its brief (no new build sign-off needed).

## Rules

- Follow the project's conventions (read CLAUDE.md and existing patterns first). Every task has a verification step.
- The spec is the scope ceiling: plan the simplest tasks that meet it, put the rest in Non-goals. Review fixes defects, it does not grow the plan.
- The plan is a living document that `dev-auto-build` updates. Include the git workflow (branch, commits, when to push). Over 20 tasks: split into phases with separate plans. File paths are relative to the target project root.
- **Refuse by default only where it is earned.** In the thing you build (not the deploy and CI gates, which still abort), a refusal or typed confirmation belongs only on an irreversible destructive action or a money move with no human in the loop. Elsewhere warn, log, and continue; the owner's go approves the action, and an UNKNOWN answer is a warning, not a refusal.
