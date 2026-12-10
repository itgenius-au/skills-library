# Spring-clean mode: one big cleanup across many repos and machines

Use this mode when the ask is a big cleanup of stale branches and only-copies across an orchestrator's child repos and more than one machine ("spring clean", "big cleanup", "clean up everything"). It puts Phase 0, the machine-wide sweep (`references/machine-wide-sweep.md`) and stale-work mode (`references/stale-work.md`) in one order. It adds two things: fact cards, which sort every stale branch into a bucket, and cohorts, which let the owner approve a whole batch of safe deletes with one word.

Every rule of those files still applies (archive before every delete, keep backups and long-lived branches, never force-push, pre-remove gate before every worktree remove).

## Contents

1. [The order](#1-the-order)
2. [Fact cards](#2-fact-cards)
3. [Cohorts](#3-cohorts)
4. [A busy owner, and the next round](#4-a-busy-owner-and-the-next-round)
5. [Lessons](#5-lessons)

## 1. The order

1. **Read-only sweep of every machine.** Build the Phase 0 table on each machine.
   - **Another Mac on the same network:** `ssh <user>@<host>.local` with a key (the tailnet can show it offline for weeks while the local network reaches it: try both). Over SSH `git fetch` can fail on a locked login keychain: then compare that Mac's branches with this machine's freshly fetched `origin` refs, never its own old refs.
   - **A shared Linux VM:** reach it the way the VM's own docs say (for example IAP SSH), then audit each account as its owner (`machine-wide-sweep.md`, section 2).
2. **Make every only-copy durable before any delete.** Push each one to a backup branch and read it back (`machine-wide-sweep.md`, section 3). A branch with sensitive files, or one whose push would start CI, goes to a restricted bundle instead, as that section says. Delete nothing until every only-copy is on origin or in that store.
3. **Check your external session log, if the owner keeps one.** Before you remove worktrees or ask the owner to archive sessions, check that the sessions behind them are stored (`session-vault-search`). Match by session id and by record id, not by time: a resumed session can write its records under another session id. Compare what is missing with the log's skip list before you call it a gap; backfill a real gap only as a dry run, then the owner's go, then one load, then a read-back.
4. **Easy local tidy.** Show the full list for each step, and one go approves that list only: fast-forward each main with `--ff-only`; delete local labels with `git branch -d` (it deletes a label only when its commits are on its upstream or on the checked-out branch, so they stay reachable; delete only labels whose upstream is `origin/<default>`, or is gone with every commit on `origin/<default>`); remove merged worktrees with `spring-clean-worktrees.md` steps 1 to 5 (protect live sessions, classify every worktree, clean in batches): its re-checks are the pre-remove gate for this mode, so do not run the bash gate as well. Its step 6 lists sessions and scheduled tasks.
5. **Fact cards** for every stale branch (section 2).
6. **Cohorts, simplest first** (section 3).
7. **Record each cohort** in one audit doc, and park the rest for a later round (section 4).

## 2. Fact cards

Write one TSV row per stale branch; use a script for the facts and give cheap sub-agents only the judgement calls.

| Column | What it holds |
|---|---|
| `repo`, `ref`, `kind` | repo, branch, and `remote`, `local` or `pr` |
| `age_days` | days since the later of the tip commit and the PR's last update |
| `commits_ahead`, `files_touched` | size of the branch against the default branch |
| `added_lines`, `missing_lines`, `verdict` | from `added-lines-check.sh` |
| `main_changed_all_files` | `yes` when the default branch changed every file the branch touches after the fork |
| `file_mix` | `docs`, `code` or `mixed-docs+code` |
| `pr` | `<number>:<state>`, or `none` |
| `first_subject`, `bucket` | the first commit subject, and the bucket below |

| Bucket | Test | What happens |
|---|---|---|
| `LANDED` | `added-lines-check.sh` prints `verdict landed` | a cohort: archive, then delete |
| `SUPERSEDED` | some added lines are missing, the tip is the head of a merged PR into the default branch, and the default branch changed those lines later | a cohort, after the line trace in section 3 |
| `DOCS-ONLY` | unique lines in docs files only | the owner picks: land them (stale-work 3b, the docs-only path) or drop them |
| `REAL-WORK` | unique code lines | the owner picks: finish, drop or keep. Never in a cohort. |
| `ERROR` | the check failed or ran out of time | run it again with more time |

- A `backup/` branch reads as `REAL-WORK` on purpose. It is an only-copy: keep it.
- Give each branch a time limit (a huge branch can use up a 15-minute check).
- Count the cards per repo against the `stale-inventory.sh` rows, so a filter bug cannot drop branches silently.

## 3. Cohorts

A cohort is a batch of branches that pass the same gate. Run the cohorts in this order: `LANDED` first (the smallest repos first), then `SUPERSEDED` one repo at a time. The `DOCS-ONLY` and `REAL-WORK` lists come last.

1. **Check the cohort before you show it.** Run `cohort_plan.py` (step 4) once into a scratch folder to get each row's current tip and verdict. For `--gate superseded`, also trace each line that `added-lines-check.sh --show-missing` lists to the later main commit that changed it (`git log -S '<line>' origin/<default>`). Drop any row you cannot trace.
2. **Show the cohort as a table:** one row per branch, with repo, branch, short tip SHA, age, and why it is safe. Also say in plain words what the batch holds, for example "deploy records and plan docs from September, all merged".
3. **One go approves every row on the table, and nothing else.** Every item is shown, so this meets stale-work's per-item approval. A recheck that drops a row needs no new go. A row added after the go, or a row whose tip SHA changed, needs a new go. Build the step 4 cohort file from exactly the rows on the table: an `OK` row that was not on the table (for example one that was `SKIP` when you built it and has aged past the limit since) needs a new go too.
4. **Recheck right before the run, into a new empty folder:**

   ```bash
   python3 "${CLAUDE_SKILL_DIR}/scripts/cohort_plan.py" --root <engineering root> --cohort <cohort.tsv> \
     --gate landed|superseded --out-dir <new empty dir> [--in-use <other machine's branches.tsv>]... [--min-age-days 30]
   ```

   - The cohort TSV has `repo<TAB>branch<TAB>pr`. The PR number is required for `--gate superseded`; for `--gate landed` give it whenever the branch has a PR, so the age counts the PR's last update. A row with no PR still needs the trailing tab (an empty third field is exit 2, `cohort_plan.py:85`).
   - The script fetches, reads the default branch from the server, rechecks every row, skips protected, in-use (`--in-use`: `repo<TAB>branch` rows from another machine, `*` matches every repo), checked-out and fresher-than-`--min-age-days` branches (`cohort_plan.py:236-282`), applies the gate, and writes `<repo>.plan.tsv` for `stale-archive.sh`. `--out-dir` must be absent or empty (`:337-341`).
   - It prints one `OK`, `SKIP`, `GONE` or `ERROR` line per row, then a `SUMMARY`. Compare each `OK` row's short SHA with the table: a different SHA needs a new go for that row.
5. **Act on the exit code:**
   - **0:** go on to step 6 with these plans.
   - **1:** some row or repo is `ERROR`. Use no plan from this run. Fix the cause, or drop the row (it needs no new go), then run step 4 again into another new empty folder.
   - **2:** a usage error. No plan was written. Fix it and run step 4 again.
6. **Per repo:** run `stale-archive.sh` as a dry run, then with `--exec`, then `stale-archive-verify.sh` on the record. Use the plan from step 4, and pass the repo's own folder as `--repo`. A stop in one repo (`NOT-DELETED-*`, `DELETE-FAILED`, a verifier `FAIL`) stops the cohort: report it before the next repo.
7. **Record the cohort and push the record** before you start the next cohort.

## 4. A busy owner, and the next round

- **Lead with what one yes or no settles.** When the owner has no time to triage, show only the cohorts that one word approves, each with a short description. Park everything that needs a decision per branch for a later round, and say what is parked.
- **Hand the next round over so any machine can run it:** copy the fact cards, cohort records and run scripts to the private backup bucket (secret scan first, file count matched after), and write the parked list in the audit doc with the bucket path.

## 5. Lessons

- **`MISSING` from `added-lines-check.sh` is not unique work on its own.** A squash-merged branch whose lines main changed later reads `MISSING`: use the superseded gate and the line trace.
- **A PR closed without a merge can still have landed** through another PR. The landed gate finds this, and the superseded gate does not: it needs `MERGED`.
- **`stale-archive.sh` keeps local labels** (`DELETED-REMOTE+LOCAL-KEPT`, `stale-archive.sh:243-247`). For a branch checked out in a worktree, remove the worktree first (pre-remove gate), then delete the label as stale-work 3c says.
- **Counts drift between the plan and the run.** A dry-run count can mix local and remote rows of the same branch. Measure again, and quote a total only after the verifier ran.
- **Read the script's own exit code:** without `set -o pipefail`, `$?` after `... | cut ...` is the exit code of `cut`; read `${PIPESTATUS[0]}` or run with no pipe.
- **`--root` needs each repo as a folder named after it.** A repo whose name equals the folder name of `--root` resolves to `--root` itself, so a checkout folder with any other name (the orchestrator repo, for example) has no such folder. Make a scratch folder of symbolic links, one per repo (`ln -s <checkout> <scratch>/<repo>`), and pass that folder as `--root`.
- **Say how old each `--in-use` list is.** A list from another machine is a snapshot. Put its date in the cohort table text, and make a new one when that machine was used since. Where you log sessions to a queryable store (`session-vault-search`), also check recent `git_branch` values, with a branch you know was used as the positive control.
- **A second archive run on the same day** writes `<repo>-branch-archive-<date>-2.bundle` and never overwrites the earlier bundle (`stale-archive.sh:220-223`); pass a distinct `--out` to each run (the default record file is overwritten by a second run from the same folder), and copy each bundle name from the record into the report.
- **The bucket steps run as the session's own gcloud identity.** Where that is a narrow service account, the handover-folder read and bundle copy can fail with 403: set `CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT` on each script's command line (the `gcloud` calls are inside the scripts), and do not change the shared active profile.
