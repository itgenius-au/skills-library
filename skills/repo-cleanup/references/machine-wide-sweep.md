# Machine-wide sweep (every account, every clone)

## Contents

1. [Find every repo](#1-find-every-repo)
2. [Other Linux accounts](#2-other-linux-accounts)
3. [Prove where the work is](#3-prove-where-the-work-is)
4. [Before any delete](#4-before-any-delete)
5. [Copied worktrees](#5-copied-worktrees)
6. [Shell traps](#6-shell-traps)
7. [Secrets found on the way](#7-secrets-found-on-the-way)

Use this when the ask is "check this machine for stray repos" or "find work from old sessions that never reached main or origin", not just one repo. The Phase 0 table covers child repos under one parent. A whole machine also hides work in `/tmp` clones, in other Linux accounts, and in agent workspaces.

Everything here is **read-only** until the per-item approval gate. Only the fetch as the owner (section 2) runs before that gate: it changes no branch or working file, and you report it. The backup push (section 3) creates a branch on origin, so it is a write: it goes on the approval table and runs only after the go. Deletions still follow Phases 3-5.

## 1. Find every repo

Find every `.git` on the machine (`find / -xdev`, pruning `/proc`, `/sys`, `node_modules`, `.cache`, `.venv`), then:

- Drop test fixtures (pytest dirs, review-scratch repos whose `origin` is a local bare repo) and package caches. Keep only repos with a real hosted `origin`, plus any repo whose `origin` is a local path to a real repo (commits there are not on the host).
- Group checkouts by `git rev-parse --path-format=absolute --git-common-dir`, so a repo and its worktrees are audited once.
- A path that fails `rev-parse` is not safe to skip. Inspect it: a "dubious ownership" error means another user owns it (read with `GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0='*'` in a script); a `.git` FILE pointing at a missing gitdir is a copied worktree (section 5).
- Agent tools can keep private checkouts outside the usual folders (for example an orchestrator's per-issue workspaces under a hidden dot-folder in the owner's home). Sync tools usually do not look there. Include them.

## 2. Other Linux accounts

A process cannot read another account's home (mode 750). If you have sudo, audit **as the owner**, not as root, so nothing root-owned lands in their repos:

```bash
cd /tmp                                   # the owner must be able to stat the cwd, or git fails "failed to stat ... Permission denied"
sudo -u <owner> -H env GIT_OPTIONAL_LOCKS=0 bash /path/to/audit-script.sh --no-fetch
```

- `GIT_OPTIONAL_LOCKS=0` stops `git status` from rewriting the owner's index. Run the inventory pass with `--no-fetch`: the owner's tracking refs are stale, so do not trust them for a verdict.
- Before the section 3 checks, fetch once: the section 3 checks (`git cherry`, `git merge-tree`, `added-lines-check.sh`) compare against `origin/<default>`, and finding branches by their `[gone]` upstream needs a prune, so all of them need fresh tracking refs. With host read access, fetch as the owner, in this order:
  1. Save the current tracking refs to the report: `git for-each-ref --format='%(refname) %(objectname)' refs/remotes/origin`. A prune deletes a stale tracking ref and its reflog, which can be the last local pointer to a commit the host no longer has; the saved SHAs keep it findable.
  2. Fetch with auto-gc off, so the fetch cannot prune unreachable objects: `git -c gc.auto=0 fetch --prune origin`.

  It touches no branch and no working file. Say in the report that you fetched. Without host read access, do not fetch: verify against the host only.
- If the owner has no host credential, push their local-only work by writing a `git bundle` as the owner, importing it into a scratch bare repo as yourself, verifying the tip SHAs and `fsck`, then pushing a NEW backup branch (no force).
- If sudo is gone mid-session (access can be revoked by design), stop. Hand the owner a script that re-verifies each item and acts only on the account that runs it.

## 3. Prove where the work is

"Unpushed" on a local branch usually means **squash-merged**: the host deleted the merged branch, and `fetch --prune` removed the tracking ref, so the old SHAs look local-only. Clear or confirm each flagged branch:

| Evidence | Check |
|---|---|
| Merged PR | `gh pr list --repo <o>/<r> --head <branch> --state all --json number,state,baseRefName,headRefOid` with `headRefOid` = branch tip and base = default branch |
| Patch already on main | `git cherry origin/main <branch>` shows `-` for every commit |
| Content on main | per-file blob compare, `git rev-parse <branch>:<f>` vs `origin/main:<f>`; or the share of added lines present on main |
| Commit on the host at all | `gh api repos/<o>/<r>/commits/<full-sha>` (404 = not there) |

A 404 is a finding only with a **positive control**: query a commit you know is on `main` first. Otherwise a wrong SHA form or a token problem reads as "not on the host".

**Run the checks cheapest first:**

Run steps 1 and 2 on every branch: a branch is clean only when both pass. Run step 3 only on the rest.

1. `git cherry origin/<default> <branch>` with no `+` line. On its own this is not enough: `cherry` compares patches, not current content, so a change that main later reverted still shows `-`. Step 2 catches that.
2. A merge that changes no branch, ref or working file (git 2.38 or later): `git merge-tree --write-tree origin/<default> <branch>`. If it exits 0 and the first output line equals `git rev-parse origin/<default>^{tree}`, the branch adds nothing: clean. Exit 1 means a conflict, which is expected: record it and go on (under `set -e` it would stop the loop). Any other exit (128: unrelated histories, or an older git) is a failed check, never clean. This cleared most of the squash merges that `git cherry` marks `+`.
3. `added-lines-check.sh` only on the rest (a merge conflict, a changed tree or a failed step 2). A conflict does not mean unique work: conflicting branches can still have every added line on main. It is slow on large branches (over 10 minutes on big repos), so run one background job per account, not one job for all.
4. PR lookup, a search for the tip on origin branches (`git branch -r --contains <tip>`), and the commits API, on what is still open.

**A commit the commits API finds is not always safe.** When no branch, tag or PR head points to it (a branch got more commits after its PR merged, then the branch was deleted), GitHub can garbage-collect it. Save such a branch, and every branch the API cannot find, as a backup branch on origin. Do these steps in order, as the owner:

1. **Check what the push publishes.** List the files its new commits touch, merge commits included: `git log -m --name-only --format= origin/<default>..<branch> | sort -u`. If any file holds a credential, a key, a `.env`, customer data or HR data, do not push: save a bundle to a restricted store the owner names, as `references/stale-work.md` (section 3a) says, and report a credential for rotation.
2. **Check the triggers at the branch tip, not on main.** GitHub runs the workflow files of the pushed commit. Read them with `git ls-tree --name-only <branch> .github/workflows/` and `git show <branch>:.github/workflows/<file>`. Do not push, and use the bundle instead, if any workflow listens to `create` (a new branch fires it), or has a `push` trigger that would match the new ref: no `branches:` filter, a `branches:` filter that matches `backup/**`, or a `branches-ignore:` that does not exclude it.
3. **Push, no force:** `git push origin refs/heads/<branch>:refs/heads/backup/<YYYY-MM-DD>/<account>/<branch>`.
4. **Read it back:** the SHA from `git ls-remote origin refs/heads/backup/<YYYY-MM-DD>/<account>/<branch>` must equal `git rev-parse refs/heads/<branch>`. Wait about 30 seconds, then run `gh run list --branch backup/<YYYY-MM-DD>/<account>/<branch>`. If a run exists, cancel it at once (`gh run cancel <id>`) and report it as a new fact before any further step.

## 4. Before any delete

- **Ignored files.** `git status` hides gitignored files, and deleting the folder removes them. Count ignored files that are not interpreter or test caches, with the pre-remove gate in `SKILL.md` (Phase 4), which runs this check, the hidden-edit check below and an in-progress-operation check, and fails closed. Anything it reports is a design artifact or data: preserve or name it. A `build/` or `dist/` folder counts as data until you have read it.
- **Idle time.** Measure the newest file mtime EXCLUDING `.git` (`find <dir> -name .git -prune -o -type f -printf '%T@\n'`). Your own `fetch`/`status` touches files inside `.git`, which makes every audited clone look fresh.
- **Live use.** Check process working directories (`ls -l /proc/[0-9]*/cwd`, needs root to see other accounts) and open files before removing a `/tmp` clone.
- **Count worktrees, not checkouts.** A repo's main checkout on `main` is "clean and merged" but is never a removal candidate. Filter to paths under the worktree folder before you report a count. The same holds for a branch checked out in a scratch clone's own folder: in `git worktree list --porcelain` the first entry is the main checkout, so mark a branch "in a worktree" only for the later entries.
- **Hidden edits.** `git status` does not show edits to files marked skip-worktree or assume-unchanged, and `git worktree remove` deletes them. Run `git ls-files -v`: a line that starts with `S` (skip-worktree) or a lowercase letter (assume-unchanged) means keep the worktree.
- **Re-check right before the remove:** the checks above take time and `git worktree remove` deletes ignored files even without `--force`, so run the clean, hidden-edit, ignored-data and live-use checks again immediately before each remove.
- **Background-job clones (`~/.claude/jobs/<id>/tmp`):** skip pinned jobs (`~/.claude/jobs/pins.json`), unfinished and recent jobs, and clones with unpushed work (use a dedicated job-clone sweep script if installed, not a hand-built batch). A hand-built batch must add those checks to everything in this section and section 3, and deletes only what is inside `tmp/`: never the job folder, `state.json` or `timeline.jsonl`.
- **Resolve paths before a batch delete.** Run `realpath` on every row when you build the table. Drop duplicates (for example pytest's `...current` links) and any row whose real path is outside the batch. Show the real path, and never delete through a link. When a linked worktree and its main clone are both in the batch, delete the worktree first, with its re-check right before it: once the main clone is gone, no git check can run in the worktree. A worktree whose main clone is outside the batch is not a plain folder delete: use the Phase 4 pre-remove gate, then `git worktree remove` from that main clone.
- **Session listing is not read-only:** `claude agents --json [--all]` can delete the registry files of dead sessions while it lists. Read `~/.claude/sessions/<pid>.json` and `~/.claude/jobs/<id>/state.json` directly.

## 5. Copied worktrees

A `cp -r` of a linked worktree keeps a `.git` FILE that points at the ORIGINAL worktree's admin dir (`<repo>/.git/worktrees/<name>`). Read `<repo>/.git/worktrees/<name>/gitdir` to see which path is registered.

- In the copy, `git status` compares the copy's files with the REAL worktree's index: "dirty" files are just the copy being older, and a plain status can rewrite that shared index. Read copies with `GIT_OPTIONAL_LOCKS=0`.
- To prove the copy holds nothing unique: for each modified file, `git hash-object <file>` and `git cat-file -e <hash>`. A hash already in the object store came from a commit or the index.
- **Remove a copy with `rm -rf` only.** `git worktree remove` on the copy deletes the real worktree's admin data.

## 6. Shell traps

- `find -size -1M` matches only EMPTY files (sizes round up to whole MiB): use `-size -1024k`.
- A worktree-isolated agent session refuses `git -C <other repo>`, env-injected git config and loops mixing variables or `$(...)` with git: write each step as a script file and run it with one plain command.
- `IFS=$'\t' read` joins empty fields. A tab is whitespace to `read`, so two tabs in a row count as one and every later column moves left. A `git for-each-ref --format` line has empty fields (a branch with no upstream), so use a separator that is not whitespace, for example `|`.

## 7. Secrets found on the way

A machine sweep often finds secret files in shared `/tmp` that every account can read (service-account key JSON, bare token files, keys inside logs). Restrict each with `chmod 600` as its owner first (non-destructive). Delete only pure secret copies (a key JSON, or a bare token file of 2 lines or fewer with no spaces) idle 48h or more; leave mixed files (logs, reports, scripts) at `600`. Report service-account identities (`client_email`), never key material. Key rotation is the owner's call: check who can get a shell (local login users, SSH keys in instance and project metadata, OS Login, IAM roles that can add keys) before recommending it.
