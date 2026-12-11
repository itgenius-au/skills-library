# Stale-work mode: branches and PRs untouched for 30+ days

Use this mode when the ask is about OLD work, not git mess: "branches nobody has touched in a month", "old PRs", "merge or close stale work". It finds open PRs, remote branches, and local branches with unpushed work, with no activity for `--days` (default 30), sorts each into a class, and proposes merge or close. Every action still needs a per-item approval and the no-loss audit in SKILL.md Phase 3. The default path treats 30 days as a KEEP window for merged branches; this mode lists only items OLDER than `--days`.

## Contents

1. [Inventory (read-only)](#1-inventory-read-only)
2. [Classes and the proposed action](#2-classes-and-the-proposed-action)
3. [Act, one item at a time](#3-act-one-item-at-a-time): [3a archive](#3a-archive-first-every-time), [3b merge](#3b-merge), [3c close](#3c-close)
4. [Record](#4-record)

## 1. Inventory (read-only)

Run from inside the repo (or pass `--repo`). From a parent folder that holds several repos, run it per child repo from the Phase 0 list.

**From a worktree-bound session, work on another repo in your own clone.** The guard refuses `git -C <shared path>`, a path held in a variable, and chained commands; never use a script file to reach a checkout the guard refuses. Clone to an absolute path (the job's `tmp` folder for a background job, else a gitignored `scratch/<repo>` inside your worktree: `gh repo clone <owner/repo> <absolute path> -- -q`), pass it as `--repo` to the scripts here, and run any hand-typed git as `git -C <absolute clone path> <command>`, one plain call each. Give every hand-typed `gh` command `--repo <owner/repo>`: without it `gh` acts on your own worktree's repo, so a `gh pr close` can close a PR in the wrong repo.

A fresh clone does not hold the shared checkout's local-only branches or unpushed commits, and local-only work is the one class that can be lost. Find them by reading files, not with git: `<repo>/.git/refs/heads/`, `<repo>/.git/packed-refs` and `<repo>/.git/worktrees/*/HEAD`. List each in the record for a session that starts in that repo's main checkout; that session reviews each item under this mode's rules (liveness, ownership, the backup and long-lived rule, approval) and archives (3a) before it removes anything.

```bash
bash "${CLAUDE_SKILL_DIR}/scripts/stale-inventory.sh" [--repo <dir>] [--days N] [--all]
```

(`CLAUDE_SKILL_DIR` is this skill's folder; put it in place when reading from disk. Run each `.sh` with `bash <path>`: they have no executable bit.)

- **Default (mine):** your items are actionable; other people's show as `report-only`. **`--all` (admin):** other people's items become actionable (`other`) only when `gh api repos/{owner}/{repo}` reports `permissions.admin: true` for you.
- The script runs `git fetch --prune origin`, then only reads: it never deletes, merges, tags, pushes or comments. If `gh` is missing, not logged in or offline it warns and lists branches only.

Output: a header line, a TSV table (`KIND` pr, pr-fork, remote or local; `REF`; `PR`; `AUTHOR`; `AGE_D` = days since the later of the tip commit date and the PR's last update; `CLASS`; `SCOPE`; `NOTE`), then `# fresh items hidden: N`. Ownership of a branch with no PR is a best guess (tip author email against your `git config user.email`): check `AUTHOR` before you act on an item the script calls `mine`.

**Count branches and worktrees separately, and measure counts again.** "N worktrees with a deleted remote" in a brief can mean local branches: most have no worktree and many never had a remote. Before you plan, list both per repo: the worktrees (`git worktree list`) and the local branches whose tip is not on the default branch with their upstream (`git branch --no-merged origin/<default> --format='%(refname:short)%09%(upstream)%09%(upstream:track)%09%(worktreepath)'`; an empty `%(upstream)` means it never had a remote, `[gone]` that it was deleted). Check each one you plan to delete with `added-lines-check.sh` (section 4) and report any count that differs from the brief.

## 2. Classes and the proposed action

| CLASS | Test (against `origin/<default>`) | Propose |
|---|---|---|
| `already-merged` | Tip is an ancestor of the default branch, or merging it changes nothing (squash or cherry-pick already landed) | Archive (3a), then delete the branch and close the PR. |
| `mergeable-now` | Unique work, clean merge | Merge through a PR (3b). If the note says the default branch also changed every file it touches, read the diff first: archive and close can be the better call. |
| `needs-rebase` | Unique work that conflicts | Bring the default branch into it and merge, or archive and close. |
| `needs-human` | A `backup/` or `sync-backup/` branch, a long-lived branch (`staging`, `develop`, `production`, `release/*`), a fork PR, a PR to a non-default base, the base of an open PR, PR head gone, no shared history, or `git merge-tree` failed | Report only. Never act on it in this mode. |

Backup and long-lived branches are never merged, closed or deleted in this mode (a long-lived branch is often a deploy branch). Another long-lived name (for example `master` in a repo whose default is `main`) reads as a normal branch: check before you act. A note `checked out in a worktree` means a session may still use it: run the Phase 0 liveness and freshness checks first. A PR into a non-default base is usually dark, flag-gated work and never "merged" evidence (SKILL.md Merged-PR check). For other people's items (`other`) the default proposal is **archive and close**; merge only when the user picks it for that item.

## 3. Act, one item at a time

Present the table, oldest first, grouped by class, with your proposal per row. Then, before any delete or close:

- Ask which branches have open sessions on other machines: git cannot see them.
- On this machine, check that no open background session owns the branch. Each has `~/.claude/jobs/<id>/state.json`; it is open when `state` is `working` or `blocked`, and its transcript is the file `linkScanPath` names. Search those transcripts for the branch name, skipping your own session. Count a hit only when it comes from an action on that branch (an edit, commit, push, checkout, or `gh pr create`, `merge`, `close` or `edit`): a hit inside `git worktree list`, `git branch -a`, `git ls-remote` or `gh pr list` output is a listing, not ownership. Leave an owned branch alone and record `left alone: owned by <session>`. If a `state.json` lacks `state` or `linkScanPath`, or the transcript is missing or unreadable, that owner is unknown: treat every branch you check as `needs-human` until you know. No `jobs` folder means no background sessions (Phase 0 liveness still covers interactive ones).
- Run the Phase 3 audit for that item (Ancestor, Merged-PR, Content duplication check).
- Get an explicit approval for THAT item. Never batch. The two exceptions are a spring-clean cohort (`spring-clean.md`, section 3, rechecked by `cohort_plan.py`) and a spring-clean worktree batch (`spring-clean-worktrees.md`, step 5, rechecked by `clean_worktrees.py`): a table that shows every item, where one go approves each row shown.

### 3a. Archive first, every time

Never delete without an archive. Archive EVERY item before you close or delete it, merged or not: a squash-merged branch holds commits the default branch does not have. Never archive-and-delete a backup or long-lived branch. Archive = one tag per distinct tip (`archive/<YYYY-MM-DD>/<branch>`, a differing local tip `...--local-<short-sha>`, never overwriting a tag) pushed to origin, plus ONE restore-tested bundle per repo in a private backup bucket. `scripts/stale-archive.sh` does it for branches that exist on origin (below), choosing and de-conflicting the tag names (`stale-archive.sh:95-117`). It SKIPS a `local` row with no remote branch (`SKIPPED-GONE`, `:146`): archive those by hand: `git tag archive/<date>/<branch>--local-<short-sha> <sha> && git push origin refs/tags/<that tag>` (after the tag-publishes and CI-trigger checks), then add the tag to the bundle: `git bundle create <repo>-branch-archive-<date>.bundle origin/<default> $(git tag -l 'archive/<date>/*')`, restore-test it with `git init <tmp> && git -C <tmp> fetch <bundle> 'refs/tags/*:refs/tags/*'` (every tag must list), and copy it to the private bucket. Delete nothing until the push, restore test and copy all succeed.

**Check what a tag publishes (the script does NOT run this check).** A pushed tag publishes every commit on the branch to everyone who can read the repo, and a local-only branch was never published before. Before you write the plan, list every file any commit on the branch touched, for the remote tip and the local tip: `git log -m --name-only --format= origin/<default>..<sha> | sort -u` (`-m` includes merge commits; a file added in one commit and deleted in a later one still ships in the tag). If a file holds HR, payroll, access-audit, medical, other personal or customer data, do not tag or push that branch: leave it out of the plan TSV (the script tags and pushes the local tip of every planned branch and has no remote-only mode) and ask the owner. Archive the whole branch to a restricted store the owner names (`git bundle create <file> <branch>`, copied there and checked by hash), record where it went, and only then delete the local branch, on the owner's approval: `-d` refuses it, so use `git branch -D -- <branch>` once the restricted bundle's hash matches and the owner approved (the second exception to 3c's `-D` rule). A withheld tag must not be in the 3a bundle either: `git tag -d <tag>` before building it. If such a tag is already pushed, tell the owner and, on their approval, delete it (`git push origin --delete refs/tags/<tag>`) and check `git ls-remote origin refs/tags/<tag>` prints nothing; rebuild the bundle without that tag under a new name, delete the old object on the owner's approval, point the record's `bundle` column at the new one, and mark the row withdrawn (`stale-archive-verify.sh` then reports an expected FAIL for it: note that in the Phase 5 record). Deleting the tag does not unpublish the commits: they stay fetchable by SHA until GitHub support purges them, so tell the owner that step.

**Check the bucket's lifecycle rules first (the script does not):** `gcloud storage buckets describe gs://<bucket> --format='value(lifecycle_config)'`. A rule that deletes objects rules the bucket out. A bucket used for short-lived logs or session transcripts often has a 35-day delete rule, so it usually fails this check. Ask the user when no suitable bucket is known. Never use a public bucket.

**Run it with the script** (the plan is a TSV of `branch<TAB>sha`, the remote tip the owner approved; blank lines and `#` comments are ignored):

```bash
bash "${CLAUDE_SKILL_DIR}/scripts/stale-archive.sh" --repo <dir> --plan <plan.tsv> --bucket gs://<private-backup-bucket>/<prefix> [--exec] [--out <record.tsv>] [--allow-triggers]
```

Without `--exec` it is a dry run (it prints and records the plan and changes nothing). With `--exec` each gate stops the run before any delete (exit 1, nothing deleted after a failed gate):

- a branch whose remote tip is no longer the planned SHA is skipped (`SKIPPED-TIP-MOVED`, `:145-147`); the default branch (asked from the server, never the local `origin/HEAD`: `:61-67`) and backup or long-lived branches are never touched (`:141-144`);
- `tag_trigger_check.py` runs on every tagged tip with the real tag names; any workflow that is not `SAFE` stops the run before the tag push (`:167-186`), `--allow-triggers` overriding only a TRIGGERS or UNSURE result (exit 1) once you have read the workflow, never a missing verdict (exit 2, 127, a signal). A workflow that would run on an archive tag push means: `on: push` with no `tags` filter, a path-only filter, a `tags` filter matching `archive/...`, or `create`. Ask the user only when a tag would start a workflow or you cannot tell;
- the tag push, the empty-repo restore test (every tag listed) and the bucket copy must all succeed (`:197-227`); then each branch is re-checked and deleted with `git push --force-with-lease=<ref>:<sha>`, which the server rejects if the branch moved (`:229-248`).

The record has the columns `repo branch sha archive_tag bundle state local_tag local_sha`; states: `DRY-RUN`, `DELETED-REMOTE`, `DELETED-REMOTE+LOCAL-KEPT` (an older record may say `DELETED-REMOTE+LOCAL`), `SKIPPED-*`, `DELETE-FAILED`, `NOT-DELETED-<gate>`. A copy goes next to the bundle. Restore a branch with `git push origin <sha>:refs/heads/<branch>`, or from the bundle with `git fetch <bundle> "refs/tags/archive/<date>/<branch>"`.

### 3b. Merge

1. Decide if the repo deploys on merge to the default branch (its `CLAUDE.md`, `docs/deployment.md`, a deploy job on push in `.github/workflows/`). When unsure, treat it as deployable.
2. **Deployable repo:** do NOT merge. Mark the item "needs build path" and hand it to `dev-quick-build`: a merge there is a production deploy.
3. **Otherwise:** open a PR if there is none (`gh pr create --base <default> --head <branch> --fill`), wait for its checks, merge with the repo's usual method. A `needs-rebase` item first gets the default branch merged into it in a temp worktree; resolve, run the repo's gates, push normally. Never force-push.

**A far-behind branch whose only unique content is docs** (plans, specs, runbooks) needs no rebase: land the docs, then archive the branch.

1. List what the branch changes: `git diff --name-status origin/<default>...origin/<branch>` (three dots). A copy replaces the whole file, so copy only a doc the default branch has not touched since the fork: `git log --oneline <fork>..origin/<default> -- <path>` must print nothing (`<fork>` is `git merge-base origin/<default> origin/<branch>`). A doc the default branch changed, moved or deleted needs a hand merge.
2. Branch fresh from the default branch with no upstream (`git switch -c <new branch> --no-track origin/<default>`) and copy only those docs (`git checkout origin/<branch> -- <path> ...`).
3. Before the commit prove each copy byte-identical: `git rev-parse ":<path>" "origin/<branch>:<path>"` prints the same hash twice; `git diff --cached --name-only` lists only those docs.
4. Scan the copied files for secrets and banned words. Commit, push the new branch (`git push -u origin <new branch>`), open a docs-only PR and merge it under the rules above. In a deploy-on-merge repo stop at the open PR (step 2 above): archive and delete only after it merges through the build path.
5. After the merge check every other file from step 1 before you archive (3a) and delete (3c): run `added-lines-check.sh` on the branch (section 4), or show the branch's copy is in the default branch's history (`git log -1 --oneline --find-object=<blob> origin/<default>`). Record the evidence per file. A file with lines that exist nowhere else is unique work: land it too, or get an explicit "abandon" for it.

### 3c. Close

- **PR:** comment, then close. For someone else's item the comment names them and the way back:

  ```
  Closing as stale (no activity for <N> days) during a repo tidy-up.
  The work is kept: tag archive/<date>/<branch> at <sha>.
  To restore the branch: git push origin <sha>:refs/heads/<branch>
  ```

  `gh pr close <n> --comment "<text>"`. Add `--delete-branch` only after 3a, and only when the table has no `local` row for that branch: it also force-deletes the local branch, unpushed commits included.
- **Branch:** `git push origin --delete <branch>` (skip it for a `local` row whose branch is not on origin). The local copy is a separate manual step: `git branch -d -- <branch>` after the remote delete, only when `-d` accepts it (it refuses unmerged commits and a branch checked out in a worktree); if `-d` refuses, keep the local branch (the tag holds the commits). Never use `-D`, with two exceptions: a branch with sensitive files archived to a restricted store (3a), and a squash-merged branch, which `-d` always refuses. Use `git branch -D -- <branch>` for the latter only when all hold, checked right before the delete: `added-lines-check.sh` prints `verdict landed` (any other verdict, `UNVERIFIED` included, keeps the branch); the first field of `git ls-remote origin refs/tags/<tag>` (the lightweight archive tag 3a makes) equals `git rev-parse refs/heads/<branch>`; and the owner approved the local `-D` for that item, not only the remote delete. After `-D` the tag is the only way back. If the branch is checked out in a worktree, remove the worktree first (clean, not live, outside the freshness window, with the owner's approval, never `--force`), then delete the branch. The `Local copies kept` list `stale-archive.sh` prints offers `-d` only.

`stale-archive.sh --exec` deletes REMOTE branches only (`:243-246`) and prints that list of local `git branch -d -- <branch>` commands to run yourself. Closing a PR stays a manual `gh pr close`, after the record shows the branch as `DELETED-*`.

## 4. Record

End with the Phase 5 record: for each item, the class, the action, the SHA, the archive tag and the bundle path. Items you skipped stay listed with the reason. Verify a finished run from a clean clone, and prove squash-merged work lost nothing:

```bash
bash "${CLAUDE_SKILL_DIR}/scripts/stale-archive-verify.sh" --repo <dir> --record <record.tsv> [--restore]
bash "${CLAUDE_SKILL_DIR}/scripts/added-lines-check.sh" --repo <dir> [--base origin/<default>] [--show-missing] <ref>...
```

`stale-archive-verify.sh` reads origin and the bucket itself: for each `DELETED-*` row the branch is gone, the tag (and the local tag at `local_sha`) is on origin at the recorded SHA, and the bundle exists (`--restore` also fetches those tags from the downloaded bundle into an empty repo and compares SHAs). It exits 1 on any FAIL, a malformed header or row, an unknown state, a local tag without a full 40-character `local_sha`, or a record with rows but no `DELETED-*` row. `added-lines-check.sh` is the Phase 3 content check for squash merges (a blob compare is the wrong test there): each ref's added lines since the fork point must be on the base, in the same file or anywhere else; exit 1 if any are missing or UNVERIFIED (a changed file with no added text line: binary, mode-only, deletion-only), 2 if git failed (an ERROR line, never `landed`). Only lines with no letter or digit are ignored. Run `git fetch origin` first. Put the record, the verifier's summary and the bucket path in the Phase 5 record.
