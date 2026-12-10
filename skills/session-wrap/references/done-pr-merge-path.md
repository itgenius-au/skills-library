# Step 7: done, merge path for a PR-protected default branch

`CLAUDE_SKILL_DIR` is this skill's folder. If you read this file from disk, put that folder in its place.

```bash
BASE_BRANCH=${DEFAULT_BRANCH#origin/}
# The branch is already pushed (Step 6). Bring it up to base so the PR is a current diff, then open and merge the PR.
git -C "$WORKTREE_PATH" fetch origin "$BASE_BRANCH" -q
git -C "$WORKTREE_PATH" merge --ff-only "origin/$BASE_BRANCH" && git -C "$WORKTREE_PATH" push
gh pr create --base "$BASE_BRANCH" --head "$WT_BRANCH" \
  --title "<type>(<scope>): <summary>" --body "<what + why>"
# Merge gate: waits up to 30 minutes (run it in the background), prints the head SHA only when every check on it is SUCCESS.
# --allow-none passes a PR with no checks only when the repo has no CI. Never gate on `gh pr checks`' exit code (a
# CANCELLED check exits 0) and never pipe this line. Run the gate and the merge in ONE Bash call: SHA does not survive.
# Exit 5 = network stop (checks not read): run it again.
SHA=$(bash "${CLAUDE_SKILL_DIR}/../dev-deploy-safely/scripts/pr-checks-green.sh" --allow-none <n>); GATE_RC=$?
[ "$GATE_RC" -ne 5 ] || { echo "STOP: NETWORK: checks not read, nothing merged; run this again"; exit 5; }
[ "$GATE_RC" -eq 0 ] || { echo "STOP: checks are not green; do not merge"; exit 1; }
gh pr view <n> --json mergeable,mergeStateStatus,reviewDecision

# Try a PLAIN merge first (a merge that changes a deploy-leg path is a production deploy and follows your deploy process).
gh pr merge <n> --squash --match-head-commit "${SHA:?gate did not pass}"
# Only if refused (BLOCKED / REVIEW_REQUIRED: an author cannot approve their own PR) AND you are an authorized bypass actor
# with permission to bypass, re-run with --admin. Otherwise a code owner must approve.
git push origin --delete "$WT_BRANCH"                      # safe ONLY once the PR shows state=MERGED
```

If your team tracks work in a task tracker, link the merged PR there once it shows `state=MERGED`.

- **`mergeStateStatus: BEHIND`:** the merge is refused until `gh pr update-branch <n>`, which RESTARTS the required checks and changes the head SHA. Wait until the status is no longer `BEHIND` or `UNKNOWN`, run the gate again, merge the new SHA and confirm `gh pr view <n> --json state` = `MERGED` before any cleanup (a chained `merge && cleanup` cleans up around a refused merge).
- **Never delete the remote branch while the PR is OPEN** (it auto-closes the PR and strands the commits); `state=MERGED` is the gate on the delete.
- **No `--delete-branch` on `gh pr merge` from inside a worktree** (gh tries to check out the base locally and fails; the merge still succeeds but the branch stays): merge, then delete the remote branch as a separate op once `state=MERGED`.

Then the LOCAL cleanup (the above deleted only the REMOTE branch). **If this session RESUMED into the worktree (a pick up) rather than creating it via `EnterWorktree`, `ExitWorktree(action: remove)` refuses.** Call `ExitWorktree(action: keep)` first (it returns to the main checkout and releases the resume lock), then from the main checkout run `git worktree remove "$WORKTREE_PATH"` and `git branch -D "$WT_BRANCH"` (`-D`: the branch reads as unmerged after a squash merge; its content is on base and the remote branch is gone). Fall back to a manual post-session command only if `git worktree remove` still refuses and names another live session as the lock owner.
