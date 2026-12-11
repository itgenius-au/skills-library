# Step 7: if intent is pause

Leave the worktree and branch in place. If your team tracks work in a task tracker, post a wrap note there stating what is done, what is left, and the next step.

Report: worktree path, branch, dirty or committed state, the command to resume, remaining tasks, finding drafts awaiting a go. If the user asks for a check or an alarm after the pause, set a durable scheduled check/timer with a resume prompt built from this recap, the plan path and the branch. Every dated follow-up the recap promises gets a durable timer in this turn (Step 9, "Timers").

Write the recap as a Markdown numbered list, not a fenced block.

## Pause: merge decision (only if IS_WORKTREE=1)

Step 6 already pushed this checkpoint to the worktree branch. The question is whether it should ALSO land on the default branch now (other sessions read the default branch). Merge when the increment is docs-class (documentation, memory, `CLAUDE.md` or `AGENTS.md`, skills). If ANY non-docs path is present, stay branch-only, because a partial build is incoherent and deploy-risky on the shared branch. Exception: code already live in production from this branch merges now, because the default branch must match production. A merge that changes a deploy-leg path follows your deploy process (it is a production deploy, not a routine merge), whether the code is live or not.

```bash
CHANGED=$(git -C "$WORKTREE_PATH" diff --name-only "${DEFAULT_BRANCH}...${WT_BRANCH}")
NON_DOCS=$(printf '%s\n' "$CHANGED" | grep -vE '(\.md$|^docs/|^memory/|(^|/)CLAUDE\.md$|(^|/)AGENTS\.md$|^\.claude/)' | sed '/^$/d' || true)
printf '%s\n' "$CHANGED"
if [ -z "$CHANGED" ]; then echo "RECOMMEND: nothing to merge."
elif [ -z "$NON_DOCS" ]; then echo "RECOMMEND: merge to the default branch (docs-class only)."
else echo "RECOMMEND: branch-only (code/config present):"; printf '  %s\n' "$NON_DOCS"; fi
```

A docs-class merge of your own branch needs no confirm, unless it changes a deploy-leg path (see "deploy repo" in SKILL.md, Step 6). Then it is a production deploy and keeps your deploy gate. Branch-only: nothing more to do; go to Step 9 (pause skips Step 8). Merge: run `references/done-merge-path.md` up to and including the push and ancestor verify, but STOP before its destructive cleanup (no `git worktree remove`, `git branch -d` or `git push origin --delete`). Then ff-realign the worktree branch:

```bash
BASE_BRANCH=${DEFAULT_BRANCH#origin/}
git -C "$WORKTREE_PATH" merge --ff-only "origin/$BASE_BRANCH" \
  || echo "note: worktree branch diverged from origin/$BASE_BRANCH; ff-realign skipped - resolve manually before continuing."
git -C "$WORKTREE_PATH" push || true
```

After a pause-merge the worktree is still mounted on `$WT_BRANCH`, level with the default branch. Keep working in the same window.
