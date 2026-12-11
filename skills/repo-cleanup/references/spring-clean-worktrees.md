# Spring clean: worktrees, sessions and scheduled tasks

## Contents

- [Hard rules](#hard-rules)
- [The scripts](#the-scripts)
- [Steps](#steps-the-order-matters): 1 status, 2 sync, 3 classify, 4 inspect, 5 clean, 6 sessions and tasks, 7 hygiene, 8 report
- [Gotchas](#gotchas-the-short-list)

The worktree and session part of spring-clean mode (`spring-clean.md`), for the current OS user on one machine: a cross-repo worktree classifier with squash-merge proof, and a scheduled-task audit. Run it at spring-clean step 4 in place of a hand-built worktree list, once per account and machine. Stale branches and PRs are not this file's job (`spring-clean.md` or `stale-work.md`), nor CLAUDE.md and memory (`repo-context-cleanup`) or failing gates (`repo-health-sweep`). Other accounts and machines follow `machine-wide-sweep.md`.

## Hard rules

1. **Protect** worktrees of open sessions, fresh items (7 days for worktrees, 30 days for merged branches), locked worktrees and every `sync-backup/*` branch.
2. **Never archive a session, and never call a list "ready to archive".** The user archives each session after checking it. Report only.
3. **Never message or change another session.** The status sweep is read-only.
4. **Positive control before any "none found"** (a vault search, a log grep, a secret scan).
5. **Secrets: never print a key.** Report the file, the line and the kind. A secret found is its own decision, reported at once.
6. **Money, customer sends, authz and secret changes found on the way** go to their own skill or session, with the user's go there.
7. **Read every number from live state.** UNKNOWN is a result to report, never a pass.

## The scripts

All in `${CLAUDE_SKILL_DIR}/scripts/` (stdlib Python; tests in `scripts/tests/`; if you read this file from disk, put this skill's folder in place of `CLAUDE_SKILL_DIR`). Run each as one plain command: in a worktree-bound session the guard refuses hand-typed `git -C <other checkout>`, loops and heredocs, and a sub-agent bound to the same worktree meets the same refusals. Do not switch worktrees while a sub-agent runs.

| Script | Step | Writes? |
|---|---|---|
| `classify_worktrees.py` | 3 | No (runs `git fetch --prune origin` per repo unless `--no-fetch`) |
| `clean_worktrees.py` | 5 | Dry run by default; `--execute` removes worktrees in batches A, B and D (C and DIRTY are dry run only) |
| `audit_triggers.py` | 6 | No |

They reuse `added-lines-check.sh` (beside them) and `session-status-sweep`'s `sweep_sessions.py` by path.

## Steps (the order matters)

### 1. Status: protect live work

```bash
python3 "${CLAUDE_SKILL_DIR}/../session-status-sweep/scripts/sweep_sessions.py" --json > <work dir>/sessions.json
```

(after running [`session-status-sweep`](../../session-status-sweep/SKILL.md)). Every worktree that a live session's cwd or registry points at is protected, your own cwd included. Sessions on another machine or account are not in this file: ask the user which worktrees those use and pass each as `--protect-path` in step 3. If the command fails or prints no JSON, stop: do not go on with `--no-protect-list`. Keep the work files (`sessions.json`, `classify.tsv`, logs) in the session scratch folder, not in a worktree the table lists.

### 2. Sync (optional)

With a machine-sync skill (for example [`machine-move`](../../machine-move/SKILL.md)): run its sync for this account, dry run first, then the user's go, then execute. Otherwise skip: step 3 fetches each repo itself, and work not on origin reads `LOCAL-ONLY-work`, which you back up by hand before any removal. Read the whole closeout part of the sync log (a `tail` on a combined log hid which worktrees the sync removed). If the sync fails, report it and go on to step 3 only with the user's OK. On a shared agent VM check the account's Remote Control processes before and after the sync.

### 3. Classify every worktree (read-only)

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/classify_worktrees.py" --root <workspace root> \
  --protect <work dir>/sessions.json --out <work dir>/classify.tsv
```

It prints a count per verdict and per repo. Verdict, first match wins (`classify_worktrees.py:decide`, lines 44-64):

| Verdict | Meaning | Batch |
|---|---|---|
| `KEEP-SESSION` | a live session holds it (protect list) | none |
| `UNKNOWN` | a check failed; the note says which | none: fix and classify again |
| `MISSING-DIR` | the folder is gone; `git worktree prune` clears the record | none: report it |
| `KEEP-LIVE` | transcript in the last 10 minutes, or a process on the path | none |
| `KEEP-locked` | `git worktree lock` | none |
| `DIRTY-review` | uncommitted or hidden changes, or a rebase or merge in progress | step 4 |
| `KEEP-fresh` | transcript or commit in the last 7 days, or the worktree was added in the last 7 days | none |
| `MERGED-ancestor` | HEAD is an ancestor of the default branch | A |
| `MERGED-lines-landed` | every added line is on the default branch (squash merge) | B |
| `pushed-unmerged` | not merged; HEAD is on an origin branch | D |
| `LOCAL-ONLY-work` | not merged, not on origin (another remote does not count) | C |

Exit **0**: every row has a verdict. **1**: the table is written but a row is `UNKNOWN` or a listed repo was skipped: read stderr, report each, leave those rows alone. **2**: usage or read error, no table. Columns and rules: [worktree-verdicts.md](worktree-verdicts.md).

### 4. Inspect the edge cases before you ask

- **Each `DIRTY-review` row:** show the dirty files (the `note` column names the first five) and test whether the change is already on the default branch: the DIRTY dry run in step 5 prints that proof per file, or why it cannot be proven.
- **Each row with `ignored` above 0:** show the ignored non-cache files (`note` names the first five; read the folder for the rest). `git worktree remove` deletes them.
- **Secrets:** scan the dirty diffs AND the default branch for committed keys, with a positive control. Report the file and the kind, never the value (a committed key can sit on a default branch for months).

### 5. Clean, one batch at a time, on the user's go

For each batch: run the dry run, show the user **one table with every item**, and get a go for that batch. The user may strike items: put their paths in an exclude file.

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/clean_worktrees.py" --tsv <work dir>/classify.tsv --batch A --protect <work dir>/sessions.json
python3 "${CLAUDE_SKILL_DIR}/scripts/clean_worktrees.py" --tsv <work dir>/classify.tsv --batch A --protect <work dir>/sessions.json --exclude <struck paths file> --execute
```

| Batch | Rows | Action |
|---|---|---|
| A | `MERGED-ancestor` | `git worktree remove`, then `git branch -d` only when the branch tracks `origin/<default>` or its upstream is gone. The branch stays when it is the default, a long-lived or a backup branch (`BRANCH-STAYS`), when its last commit is under 30 days old (`BRANCH-FRESH`), or when it has no upstream or tracks another branch (`BRANCH-KEPT`: delete it through the cohorts, archive first) |
| B | `MERGED-lines-landed` | remove the worktree, keep the branch |
| C | `LOCAL-ONLY-work` | **dry run only.** Lists every path a backup push would publish (`WOULD-PUBLISH`) and whether a key-like file or a CI workflow would block it. Back the work up by hand (`machine-wide-sweep.md`, section 3), then classify again: the row becomes `pushed-unmerged` |
| D | `pushed-unmerged` | remove the worktree, keep the branch (`git worktree add` brings it back) |
| DIRTY | `DIRTY-review` rows | **dry run only.** Prints, per dirty file, whether it equals the default branch in content and mode, or why that cannot be proven. Decide each worktree by hand (SKILL.md Phase 4, "Worktree, dirty") |

`--execute` with batch C or DIRTY exits 2 and changes nothing (`clean_worktrees.py:594-598`); a table older than 24 hours is refused (`:616-617`); `--protect` is required (`:602-603`). The script never uses `--force`, never pushes, and never deletes a branch outside batch A. Branch deletion beyond batch A is a separate pass: the spring-clean cohorts or stale-work mode (archive tag plus bundle first). Never delete a `sync-backup/*` branch.

**The re-checks are the pre-remove gate for this mode** (`clean_worktrees.py`, `local_checks` and `check_item`, lines 422-495; list in [worktree-verdicts.md](worktree-verdicts.md)). The first `FAIL` stops the batch and lists the remaining rows as not processed.

**Read the exit code and the output, every run:**

- **0:** every item was removed or already gone. Report the count.
- **1:** some items were kept or failed, each with its reason (`KEEP`, `FAIL`, `BRANCH-KEPT`). Report them as still open. Never retry one with `--force`, `-D` or a hand-typed remove. A `FAIL` line says whether the worktree folder is still there: when it says the folder is gone, look at that repo before the next batch.
- **2:** usage or read error, nothing done: fix the input.

What a failure leaves behind: [worktree-verdicts.md](worktree-verdicts.md#failure-paths).

### 6. Sessions and scheduled tasks: list only

Follow [sessions-and-tasks.md](sessions-and-tasks.md). Sessions: list them by kind with claude.ai title, link and login; propose no archive. Old background jobs: check `get_session` before you say a job needs anything. Scheduled tasks: save every page of `list_triggers` (each page after the first with a top-level `"cursor"` field), then `python3 "${CLAUDE_SKILL_DIR}/scripts/audit_triggers.py" <page files...>`. Exit 0: every row read. 1: a row is `UNKNOWN` (read that task by hand) or the table is `PARTIAL`. 2: a page is unreadable or the set is incomplete: fetch the missing pages. Never report "no dropped follow-ups" from a run that did not exit 0. For each `DROPPED` task offer a read-only rescue. Every session under `PINS-SESSION` is protected.

### 7. Hygiene finds (report; act only on a go)

- **Service-account key files in shared temp folders:** find what wrote the file before you remove it, so it does not come back. Report the identity, never the key.
- **Plugin cache size** (`~/.claude/plugins/cache`): report as a candidate; never prune while a session may still load an old copy.
- **Transcripts a session-log sync skipped:** parse errors in the sync log.

### 8. Report

Before and after counts per verdict; every action with its SHA (from the clean log) and every backup branch made; every item kept, with its reason, and every decision still open; the follow-ups you logged. No customer data: names of worktrees and branches only.

## Gotchas (the short list)

- **A squash merge never passes the ancestor test,** so a sync closeout keeps every squash-merged worktree: that is why step 3 exists. A merged PR is not proof: the `pr` column is information only.
- **`ListAgents` names collide:** send with the `[ref]`. A session shown as archived needs no archive (`get_session` first). A replayed session can hold an old open question: read its last summary before you call it empty.
- **Deleting a scheduled task deletes every session it started.** Give the user the routine link, or turn the task off; do not delete.

More: [spring-clean-gotchas.md](spring-clean-gotchas.md). See also `spring-clean.md`, `stale-work.md`, `machine-wide-sweep.md` (this folder), `session-status-sweep`, `session-recovery`.
