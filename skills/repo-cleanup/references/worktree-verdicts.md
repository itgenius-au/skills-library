# Worktree table: columns, inputs, re-checks, failure paths

Reference for steps 3 and 5 of `spring-clean-worktrees.md`.

## Contents

- [Inputs of classify_worktrees.py](#inputs-of-classify_worktreespy)
- [Columns](#columns)
- [Rules the script enforces](#rules-the-script-enforces)
- [Re-checks in clean_worktrees.py](#re-checks-in-clean_worktreespy)
- [Failure paths](#failure-paths)

## Inputs of `classify_worktrees.py`

- `--root`: the workspace root. The root repo is scanned, plus its child repos (never the main checkout of a repo: only linked worktrees are rows).
- Child repos: `--repos-file`, else `<root>/scripts/child-repos.txt` if it exists (first field of each line; `#` comments), else every immediate subfolder with a `.git`. A listed repo that is not there is named on stderr as `SKIPPED` and the run exits 1.
- `--protect`: the session list: `sweep_sessions.py --json` output, a JSON list of paths, or one absolute path per line. A missing or unreadable file is exit 2. A session with no `cwd` and no `worktree` prints a WARNING: find where it works and pass that path with `--protect-path`.

## Columns

| Column | Meaning |
|---|---|
| `repo`, `repo_dir`, `path`, `branch` | repo (relative, absolute), the worktree folder, branch name or `(detached)` |
| `verdict` | see `spring-clean-worktrees.md` step 3 |
| `live` | `LIVE`: a transcript changed in the last 10 minutes, a process has its cwd inside the folder, or a command line names it |
| `fresh` | `yes`: a transcript or the HEAD commit is under 7 days old, or the worktree was added under 7 days ago (a review snapshot made minutes ago from an old commit is fresh) |
| `dirty` | lines of `git status --porcelain`, plus files marked skip-worktree or assume-unchanged (the note says `hidden:n`) |
| `locked` | `locked` or `-` |
| `upstream` | `pushed`, `UNPUSHED:n`, `NO-UPSTREAM`, `GONE` (upstream deleted), `DETACHED`; `(onOrigin)` when HEAD is on origin under another ref; `NO-UPSTREAM(local-upstream)` or `(not-origin)` when the branch tracks a local branch or another remote, which proves nothing |
| `ahead`, `ancestor` | commits not on the default branch; `yes` when HEAD is an ancestor of it |
| `pr` | `#12:M:tip` = PR 12, merged, PR head equals HEAD; `:old` = PR head is another commit; `:base=staging` = not into the default branch; `none`; `?` = gh failed. Information only |
| `lines` | `added-lines-check.sh` verdict: `landed`, `MISSING`, `UNVERIFIED`, `ERROR`, or `-` (not run; `--all-lines` runs it everywhere) |
| `age_days`, `ignored` | age of the HEAD commit; count of ignored files that are not regenerable caches |
| `head`, `default`, `note` | the classified commit; the default branch ref; errors, hidden files, a sequencer in progress, the first five dirty and ignored non-cache paths |

## Rules the script enforces

`classify_worktrees.py:44-64` (`decide`) holds the verdict order: `UNKNOWN` on any failed check (a git error, failed fetch, unreadable process list, or `lines` = `ERROR`); freshness before the merged verdicts (a session paused yesterday has no live process); `MERGED-lines-landed` only on `landed` (a merged PR is not evidence; `UNVERIFIED`, a binary or deletion-only change, is not landed); `pushed-unmerged` only with an origin tracking ref that contains HEAD; a `GONE` upstream with lines not landed is `LOCAL-ONLY-work` (the local branch is the only copy: back it up first).

## Re-checks in `clean_worktrees.py`

Per item, right before the removal, after one `git fetch --prune origin` per repo (a failed fetch is a `FAIL` and stops the run; a default branch that differs from the table's keeps the item): `local_checks` (`clean_worktrees.py:422-475`) re-checks registration and lock, protect list, HEAD and branch against the table, hidden edits, in-progress operations, dirty state, ignored non-cache files (`--allow-ignored` only after the user saw the list), live transcript and processes, the freshness window and the detached-HEAD rule; `check_item` (`:477-495`) adds the batch's own proof (A ancestor, B lines still `landed`, D an origin branch still holds HEAD, DIRTY ancestor-or-on-origin plus the per-file proof). The DIRTY per-file proof is `dirty_proof` (`:135-172`: a staged change that exists nowhere else, a mode change, a rename, a conflict, a symlink or a folder is not provable and the item stays); batch C is dry run only (`backup_check`, `:547-565`: the backup name is not already on origin at another commit, and `publish_check`, `:498-512`, refuses secrets and a push that would start CI). A detached worktree is kept in batches B and DIRTY unless HEAD is an ancestor of the default branch (`local_checks`, the detached-HEAD check); a `sync-backup/`, `backup/` or `release/` branch or a long-lived name is never deleted (`spring_lib.py:29-31`). Batch A deletes the branch only when it is not the default or a `sync-backup/`/`backup/` branch, is an ancestor of the default branch, and its last commit is 30 days old or more (`BRANCH-STAYS` and `BRANCH-FRESH` are the rule, not failures, and do not change the exit code).

The exclude and approved files hold absolute worktree paths, one per line; a path that is not a row of that batch is exit 2 (`:628-631`), so a typo cannot remove an item the user struck.

## Failure paths

| What fails | What it leaves behind | What the user sees | Retry |
|---|---|---|---|
| A re-check | nothing changed | `KEEP <path> <reason>`, exit 1 | Classify again when the reason is gone |
| The fetch at the start | nothing changed | first item prints `FAIL ... nothing removed`, run stops, remaining rows listed under `STOPPED: <n> rows not processed`, exit 1 | Fix the network or remote, run again |
| `git worktree remove` fails | git may already have emptied the folder or dropped its registration | `FAIL ...` with one of: `still registered; folder remains, integrity unknown`; `still registered; folder emptied (N entries left)`; `no longer registered, folder left with N entries (needs rmdir)`; `folder gone`; run stops, exit 1 | Find the cause; never force. For a folder left with entries, read them before any `rmdir`; for `folder gone`, run `git worktree prune` in that repo after checking `git worktree list` |
| Batch A `git branch -d` refuses, or an error after the worktree was removed | worktree removed, branch kept | `BRANCH-KEPT <reason>` or `FAIL ... the worktree WAS removed, then the branch step failed`, exit 1 | Leave the branch for the spring-clean cohorts or stale-work mode |
| Folder gone and not registered | nothing | `GONE`, counts as done | none |
| Folder gone, still registered | stale worktree record | `KEEP ... run git worktree prune` | Prune in that repo yourself |
| Log file cannot be written | the action is unaffected | `WARNING` on stderr; every line still printed | Keep the printed output as the record |

Every line also goes to the log (`--log`, default `<tsv>.clean.log`, appended) with a UTC time and `exec` or `dry`. Restore a removed branch from the SHA on its `BRANCH-DELETED` line (`git branch <name> <sha>`) and a removed worktree with `git worktree add <path> <branch>`.
