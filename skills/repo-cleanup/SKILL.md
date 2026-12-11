---
name: repo-cleanup
description: "Safely audit and clean up accumulated git state across a repo - orphan branches, old worktrees, wip commits, diverged main, stale remote-tracking branches, and spring-clean sweeps behind content verification gates. Git state only; for CLAUDE.md and memory use repo-context-cleanup. Triggers on: repo cleanup, clean up git, tidy these branches, audit my branches, stale branches, spring clean, big cleanup, old worktrees everywhere."
---

# Repo Cleanup

A disciplined way to tidy git state in a repo that has accumulated branches, worktrees, "wip" commits and divergence from origin: after lots of parallel session work, before a machine move, or when you are nervous about what is where.

## The one non-negotiable rule

**Nothing is destroyed without proving first that no work is lost.** Every destructive-looking step (delete a branch, `git reset --hard`, force-push, remove a worktree) needs:

1. **A content check** proving either (a) the work exists somewhere that will not be touched, or (b) the branch/commit has no unique work.
2. **An explicit per-item approval** from the user. No batch "tidy all of these" sweeps. The two exceptions are a spring-clean cohort (`references/spring-clean.md`, section 3) and a spring-clean worktree batch (`references/spring-clean-worktrees.md`, step 5): a table that shows every item with its tip SHA, where one go approves each row shown and nothing else.

Reaching for `branch -D` or any `--force` without the audit: stop and go back to Phase 3. The reflog (about 90 days) is the emergency backstop, not the plan.

## Prerequisites

- **Confirm the scope first.** If the request does not say, ask one question: "this session's branches and worktrees only, or everything in the repo (or every repo)?" Do not start until it is answered.
- **Working tree clean** (`git status --porcelain`), or the dirty changes known and safe: commit, stash, or discard with the user's blessing.
- **Know your branch** (`git branch --show-current`): do not sit on the thing you modify.
- **Fetch** (`git fetch --all --prune`) for fresh remote-tracking refs and `gone` markers.

## Phases

### Phase 0: Multi-repo discovery (orchestrator mode only)

Skip inside a single repo. When invoked from a parent that holds several child repos (immediate subfolders with their own `.git`, for example `workspace/`), run a **read-only** sweep of every child repo and the parent into one table, no decisions, no destruction. Per repo: default-branch divergence (`rev-list --left-right --count`), local branches whose remote is `[gone]`, open worktrees with a dirty flag, count of `wip` commits on the default branch, most recent commit time. Sort by noise (gone + wips + extra worktrees + divergence) and dismiss the clean repos in one line.

**Then drill into the noisy ones one at a time:** `cd` in and run Phases 1-5 there. Never batch destructive operations across repos: the non-negotiable rule applies per repo, and a spring-clean cohort that lists several repos still gets a dry run, run and verifier per repo, and a stop in one repo stops the cohort.

**Worktree liveness.** A clean, ahead=0 worktree is not necessarily abandoned: it may be a paused session, and a process scan alone can miss a live Codex agent. Check recent transcripts and file mtimes, not just `ps`/`pgrep`; when in doubt mark it "needs human" and skip.

**Freshness windows (recently used = keep, even when merged).** Never propose to delete a **worktree** with a transcript or commit in the last **7 days**, or a **merged branch** with a commit in the last **30 days**: list it as "keep (fresh)" with its age. Also ask the user which branches have open sessions on other machines before any delete: git cannot see them.

**Worktrees across repos** (more than a handful, or before any removal): use the classifier and cleaner in [references/spring-clean-worktrees.md](references/spring-clean-worktrees.md) (steps 3 and 5); they hold the protect list, hidden-file, in-progress and ignored-data checks. Verdicts and columns: [references/worktree-verdicts.md](references/worktree-verdicts.md). `LOCAL-ONLY-work` (ahead of main, on no remote) is the only class that can lose work: **preserve it first**. `pushed-unmerged` unmounts losslessly (the branch survives on origin); delete the branch only if the work is truly abandoned. Per-item approval is still required for every removal.

**Mode pointers (read the reference before acting):**

- **Machine-wide sweep** ("check this machine for stray repos", "find work from old sessions that never reached main"): `references/machine-wide-sweep.md`. Work also hides in `/tmp` clones, other Linux accounts and agent tools' private workspaces; read the reference before auditing another account or removing a copied worktree (`rm -rf` only, never `git worktree remove`).
- **Stale-work mode (`--stale`)**: branches and PRs untouched for 30+ days: `references/stale-work.md`. Archive EVERY item first (tag plus bundle in a private backup bucket) before any close or delete, never merge in a repo that deploys on merge (hand to `dev-quick-build`), keep the per-item approval and the Phase 3 audit. Backup branches (`backup/`, `sync-backup/`) and long-lived ones (`staging`, `develop`, `production`, `release/*`) are always kept.
- **Spring-clean mode** ("spring clean", "big cleanup", "clean up everything" across child repos and machines): `references/spring-clean.md`. Fact cards sort each stale branch into `LANDED`, `SUPERSEDED`, `DOCS-ONLY`, `REAL-WORK` or `ERROR`; cohorts are tables one go approves, rechecked by `scripts/cohort_plan.py` right before the run. `DOCS-ONLY` and `REAL-WORK` never go in a cohort: the owner decides each. Worktrees, sessions and scheduled tasks: `references/spring-clean-worktrees.md`, which links [references/sessions-and-tasks.md](references/sessions-and-tasks.md) (list sessions and scheduled tasks, never act on them) and [references/spring-clean-gotchas.md](references/spring-clean-gotchas.md).

### Phase 1: Discovery

Do not classify until you have the full picture. Run and keep visible: `git status --porcelain`, `git branch -vv`, `git worktree list`, `git stash list`, `git log --all --not --remotes --oneline`, and `git rev-list --left-right --count origin/main...main` (output "commits on origin not local, commits on local not origin"). A machine-sync routine may already have auto-pruned narrow, pre-authorized merged branches: if one you expected is missing, check `git reflog` and the sync log before treating it as lost.

### Phase 2: Classify every item

For every branch, worktree and unpushed commit block ask: is it an ancestor of the default branch (deletion cannot lose anything)? Does it have unique commits (read the diffs: "wip" can hold real work, "feat: big thing" can be a duplicate)? Is the remote still there (`[origin/…: gone]` means the local copy may be the only one)?

| Label | How to recognise it | Safety |
|---|---|---|
| **Ancestor** | `git merge-base --is-ancestor <branch> main` exits 0 | Safe delete: commits remain on main. |
| **Unique, content duplicated elsewhere** | commits not on main, but the touched files are byte-identical to another branch's current state | Safe delete IF you verified the hashes. |
| **Unique, not duplicated** | commits not on main, content nowhere else | Needs merge/cherry-pick/explicit "abandon" first. |
| **Remote gone, no unique work** | `[origin/…: gone]`, all commits ancestors or duplicated | Safe delete. |
| **Remote gone, with unique work** | `[origin/…: gone]`, commits not on main or elsewhere | **Only copy in the world.** Push to a new remote name first, then decide. |
| **Diverged main** | `rev-list --left-right --count` non-zero on both sides | Reconcile, never force-push. |
| **Worktree, clean, branch ancestor or duplicate** | `git status -s` empty | `worktree remove` then `branch -d`, once the Phase 4 pre-remove gate prints `CLEAR`. |
| **Worktree, dirty** | `git status -s` shows changes | **Do not touch** until the changes are committed, stashed or explicitly discarded. |

### Phase 3: Content verification (before any destructive action)

- **Ancestor check:** `git merge-base --is-ancestor <branch> main && echo SAFE`. Safe for orphan branches.
- **Net-diff check:** `git diff origin/main..main` must be empty before `reset --hard origin/main` (local-only `wip` commits that cancel out, the gitlink-cruft pattern): the working tree is already identical to the target.
- **Content duplication check:** per touched file, compare `git show <sha>:<f>` with `git show <target-branch>:<f>` by hash (`md5` on macOS, `md5sum` on Linux). Identical means the file survives even if the SHAs do not; a difference is work that would be lost: merge, cherry-pick or deliberately abandon.
- **Merged-PR check:** `gh pr list --repo <owner/repo> --head <branch> --state merged --json number,baseRefName,headRefOid`. A merged PR proves the work is on the default branch ONLY if `baseRefName` is the default branch. A PR merged into a non-default base (for example `staging`) is no evidence at all: it is usually dark, flag-gated work parked short of production, so the branch is not safe to close. With the default branch as base, a merge commit makes the branch an ancestor (run the Ancestor check); a squash or rebase merge fails the Ancestor check by design, so the evidence is `headRefOid` equal to the branch tip, the base equal to the default branch, AND a clean Content duplication check (or `scripts/added-lines-check.sh`).

### Phase 4: Decide, per item

| Situation | Action |
|---|---|
| Branch (merged or not) with a commit in the last 30 days | Keep ("keep (fresh)", with its age). |
| Ancestor branch | `git branch -d <branch>`; lowercase `-d` refuses to delete if unmerged. |
| Real unique work, clean apply | `git cherry-pick <sha>` or `git merge --no-ff <branch>`. |
| Work that would conflict | Read the diff, apply the additive parts by hand, skip no-ops and conflicts, one clean commit. |
| Content OLDER than main | The unique bits are stale: port forward (rare) or safe delete. |
| Diverged main | `git fetch && git pull --rebase`. **Never** `git push --force` to reconcile: it overwrites the remote's unique commits. |
| Worktree, clean, branch safe | Pre-remove gate below, then `git worktree remove <path>` then `git branch -d <branch>`. A squash-merged branch usually makes `-d` refuse, and a `-d` that succeeds is not proof of a merge (it also passes when merged into its own upstream): keep a refused ref; a squash-merged branch is deleted only through stale-work mode (`references/stale-work.md`), which archives it first. |
| Worktree, dirty | Commit and push, stash, or explicitly discard (with user approval), then remove. Never `worktree remove --force` a dirty worktree without a recorded decision. |
| Remote-gone branch with unique work | `git push origin <branch>:<branch>` (or a new name), THEN decide merge vs abandon. |
| `wip` commits on main | Duplicated elsewhere (hash-verified): `git reset --hard <last-clean-commit>`. Not duplicated: DSP (`git reset --soft <base> && git commit -m "<descriptive message>"`), then push. Commits that only touch `.claude/worktrees/<name>` gitlinks are net-zero plumbing: drop them once the worktrees are gone. |

**Pre-remove gate (every `git worktree remove`, run right before it).** `git worktree remove` deletes git-ignored files even without `--force`, and `git status` shows neither those nor skip-worktree edits. Save the script below to a file and run it by its literal path (`bash <file> <worktree>`) immediately before each remove, as the worktree's owner when it is another account's. Remove only on `CLEAR` (exit 0). `KEEP` (exit 1) names what it found: report it, and for changes follow the "Worktree, dirty" row. `FAILED` (exit 2) means a check could not run: never read it as clear. It runs no live-use check: check that first (`machine-wide-sweep.md`, section 4). A copied worktree is not a case for this gate: follow `machine-wide-sweep.md`, section 5. The spring-clean worktree cleaner's own re-checks (`clean_worktrees.py`, `local_checks`) are this gate for that mode: do not run both.

```bash
#!/usr/bin/env bash
set -o pipefail
wt="${1:?usage: pre-remove-gate.sh <worktree path>}"
fail() { echo "FAILED: $*"; exit 2; }
keep() { echo "KEEP: $*"; exit 1; }
err=$(mktemp) || fail "mktemp"
trap 'rm -f "$err"' EXIT
run() { out=$(git -C "$wt" "$@" 2>"$err") || fail "git $*: $(cat "$err")"; [ ! -s "$err" ] || fail "git $* wrote to stderr: $(cat "$err")"; }
pick() { got=$(printf '%s\n' "$out" | grep "$@"); [ "$?" -le 1 ] || fail "grep $*"; }
run rev-parse --absolute-git-dir; gd=$out
git -C "$wt" symbolic-ref -q HEAD >/dev/null || keep "detached HEAD at $(git -C "$wt" rev-parse HEAD)"
run status --porcelain --untracked-files=normal --ignore-submodules=none
[ -z "$out" ] || keep "changes: $out"
run status --porcelain --ignored=traditional --untracked-files=all --ignore-submodules=none
pick '^!!'; out=$got
pick -vE '(^!! |/)(node_modules|\.venv|venv|__pycache__|\.pytest_cache|\.mypy_cache|\.ruff_cache)/'
[ -z "$got" ] || keep "ignored files (the remove deletes them): $got"
run ls-files -v
pick -E '^(S|[a-z]) '
[ -z "$got" ] || keep "skip-worktree or assume-unchanged entries: $got"
for f in rebase-merge rebase-apply sequencer MERGE_HEAD CHERRY_PICK_HEAD REVERT_HEAD BISECT_LOG; do
  [ ! -e "$gd/$f" ] || keep "$f: an operation is in progress"
done
echo "CLEAR"
```

Only interpreter and test caches are hidden: a `build/` or `dist/` folder is reported, because it can hold the only copy of something. A sparse checkout marks every file outside its cone `S`, so the gate always says `KEEP` there: read the list before you decide. It keeps a detached-HEAD worktree (the remove deletes the only pointer to its commits). The full list of pre-delete checks: `references/machine-wide-sweep.md`, section 4.

### Phase 5: The destructiveness audit table

Before executing any destructive-looking plan, even one command, show a table with one row per step: **Step | Command | What's destroyed? | Recoverable?** For example: `1 | git reset --hard origin/main | commit refs <sha1>, <sha2> dropped; net diff vs origin verified empty | yes, reflog keeps both SHAs about 90 days`. Get an explicit "yes, go ahead": silence is not approval. Read each command's output; never chain several destructive operations in one bash call and assume they all worked.

## Common traps

- **Old `.gitignore` regressions:** an old branch's `.gitignore` diff that REMOVES legitimate patterns (`tmp/`, `.claude/worktrees/`) is almost always accidental: drop that change when merging forward.
- **Gitlink cruft:** commits whose only changes are to `.claude/worktrees/<name>` files (the pointers git keeps for additional worktrees) are local-only plumbing, net-zero and almost never to be pushed; a branch several commits ahead of origin with only gitlink changes is safe to `reset --hard origin/<branch>` after confirming no real content moved.
- **`claude/<random>-<hash>` branches** are Claude Code session branches, usually ancestors of main: run `merge-base --is-ancestor` on each.
- **Diverged main:** if the local unique commits look like duplicates of what is on origin, check hashes before any reset.

## Red flags: stop and confirm

- About to force-push to `main` / `master`: warn loudly and ask for explicit approval.
- Reaching for `git branch -D` (use `-d` unless you have verified unique content is preserved).
- Branch tracks `[origin/…: gone]` AND has unique commits.
- Worktree has uncommitted changes and you are about to remove it.
- A proposed merge's `git diff --stat` shows more deletions than additions.
- About to `git clean -f`: untracked files are not in the reflog, so the deletion is permanent.
- Current branch has uncommitted changes and you are about to switch or reset.
- A merge-tree preview predicts conflicts you do not understand, or a branch's commits would revert newer work on main (content OLDER, not missing).

## Finish

Order of execution: safe ancestor deletes first, then cherry-picks and merges, then the tricky ones; save "remote-gone with unique content" and "diverged main" for last. Final verify: `branch -vv`, `worktree list` and `status -s` clean, `rev-list --left-right --count origin/main...main` is `0  0`, no stashes unless deliberately kept. Record what you did: branches deleted (with final SHAs for reflog recovery), merged and how, preserved and where, and the final state.

## What this skill does NOT cover

Initial git setup, `.gitignore` design or hooks; removing secrets from history (`git filter-repo`); complex multi-branch rebase surgery; submodule surgery; rewriting public history; file, doc or skill placement and naming; CLAUDE.md and auto-memory hygiene (`repo-context-cleanup`). If the task is bigger than tidying current local state, say so and plan it separately.
