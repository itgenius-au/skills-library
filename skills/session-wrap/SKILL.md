---
name: session-wrap
description: "End or checkpoint a working session cleanly with five intents - done (complete: integrate and close), pause (staying in this window), pick up (window closing or compacting: hand off a self-sufficient resume prompt), skills checkpoint / skill sweep (deep review of session lessons, closes nothing), wrap all (pause every open window), or dcp (quick commit, secret scan, push). Summarizes work, captures durable docs, and handles git state. Triggers on: session wrap, wrap up, end session, checkpoint, skills checkpoint, skill sweep, dcp."
argument-hint: "[done|pause|pick up|skills checkpoint|wrap all|dcp] [project-name]"
---

# Session Wrap

End or checkpoint a working session in a project or worktree. The goal is durable state (docs current, work committed and pushed) and no ambiguous git or deploy state for the next person. Step 3 picks the mode; the mode decides how much of the rest runs.

## Reference files (read a file only when its row applies)

| When | Read |
|---|---|
| `dcp` (the light path below) | nothing else: do not load any reference |
| Intent is wrap all | `references/wrap-all.md`, before Step 1 |
| Step 4, every intent except `dcp` | `references/learning-capture.md` |
| Step 4, the scan prints `NOTE` or `WEAK`, or finds 0 evidence | `references/deep-scan-details.md` |
| Step 4, done, pick up or skills checkpoint, a substantive session | `references/deep-pass.md` |
| Step 4, the native Claude app (`mcp__ccd_session_mgmt__*` tools exist) | `references/sub-session-sweep.md` |
| Intent is skills checkpoint (or skill sweep) | `references/skills-checkpoint.md`, before Step 4 |
| Intent is pause | `references/pause.md` |
| Intent is pick up, and the first message of a session is "pick up" | `references/pick-up.md` |
| Intent is done: open items, held items, the closing lines | `references/done-gate.md`, `references/closing-lines.md` |
| Step 7 (grouping open items for the ask) or Step 9, writing `Follow-ups:` lines; or working a queue of follow-up rows that earlier wraps left open | `references/follow-up-queue.md` |
| Done merges straight into the default branch, or a pause approves such a merge | `references/done-merge-path.md` |
| Done, and the default branch is PR-protected (a push is rejected with `GH013`) | `references/done-pr-merge-path.md` |
| Done, and there is nothing to merge (discard) | `references/done-discard-path.md` |
| Step 8, and this session drove the Claude-in-Chrome extension | `references/close-browser-tabs.md` |

After a compaction, re-read Step 6 (secret scan and push) and Step 9 (closing lines) before you remove a worktree or end the wrap.

## Step 1: Detect the project

Take the project from the working directory, git root, worktree path and the files changed this session. If several repos were touched, wrap each separately, nested repos before the parent repo. Run `pwd`, `git rev-parse --show-toplevel`, `git status --short --branch` and `git branch --show-current`.

## Step 2: Summarize the session

Fill the table in the reader's output style (default: answer-first, short plain sentences). The style governs wording, not structure.

| Section | Content |
|---|---|
| Done | Features, fixes, reviews, deploys, docs completed |
| Discovered | Findings, gotchas, decisions (by ID, once Step 4 writes them), external service behavior, and any docs/links made or reshaped |
| Pending | Started but unfinished work, each with a **Recommend:** line |
| State | Branch, dirty files, pushed or unpushed commits, deploy state |

- Production work: name the exact deploy targets, revisions and smoke checks. Name a rollback pointer only when a deploy or check failed, the step cannot be undone, or the user asks.
- Every pending item says what it waits on and **Recommend:** the action you advise, or `No recommendation: <why>`. An item that reverses or pauses something shipped states why and what it costs, in the same line.
- "Blocked on a person" is true only for a missing access or decision you cannot supply, and the item names it. Access alone is not approval: authz, secret, data and external-message writes still need the OK.
- A "build X" item first searches the target repo's default branch on origin for X under any name. Write what you found, or `searched <repo> origin/<branch> for <words>: nothing`. If it already exists, the item is "extend or document X".

## Step 3: Decide the intent

- **done**: work is complete. Integrate to the default branch, remove the worktree and branch. This conversation can then be archived.
- **pause**: work continues in this window. Commit and push, keep the worktree, write no resume prompt.
- **pick up**: this window is closing or compacting. Commit and push, keep the worktree and branch, hand off one copyable resume prompt. Portable by default: most pick ups resume on another machine or login.
- **skills checkpoint**: a deep review that closes nothing, window stays open.
- **wrap all**: pause this window, then ask each other open window on this machine to pause itself.
- **dcp**: the light path below.

| User wording | Intent |
|---|---|
| `done`, `finished`, `close it out`, `ship it`, `merge it` | done |
| `pause`, `hold`, `waiting on`, `keep the window open`, `standby` | pause |
| `dcp`, `document commit push` | dcp. If the repo has its own `dcp` skill, run that skill and end this wrap there: it owns the commit and push |
| `pick up`, `pickup`, `compact`, `continue later`, `new session`, `for now` | pick up |
| `context full`, `context is filling up`, `running out of context`, `compacting soon` | pick up, now. Start nothing new; dispatch deep-pass agents in the background and write the resume prompt first |
| `skills checkpoint`, `checkpoint the skills`, `skill sweep`, `deep review without closing`, `push the skills but keep this going` | skills checkpoint |
| `wrap all`, `wrap everything`, `session wrap all` | wrap all. Only these words pick it |
| a bare `wrap up`, `session wrap`, `end session` | done when it is clear all the work is complete (nothing pending and nothing waiting on a person). Else pause, or pick up when the user is leaving, compacting or the window is filling. Name the intent you took in one line |

When a worktree exists and the intent is not done, never remove it. When the first message of a session is "pick up" plus an instruction to continue earlier work, the user is resuming: do not run this wrap. Read `references/pick-up.md`, section "Pick up at the START of a session means resume", before you read the brief; it holds the check that no other session already took the branch.

### dcp: the light path

For a quick save. Run Step 1, then Step 5's `git status`, then Step 6 (commit with a drafted message, secret scan, push). Fix a doc line in the same commit only when you already know it is stale. Run no scan script, no deep pass, no tracker post, no closeout, no resume prompt. Finish with one status line: `dcp: <branch> pushed at <short sha>, <n> files` (or `nothing to commit, branch level with origin`).

## Step 4: Capture what should outlive the session

Not for `dcp`. Do not rely on live memory late in a long session. In done, pick up and skills checkpoint run the deterministic scan from inside this session's worktree, then check each `EVIDENCE` line names this session's transcript:

```bash
bash "$SKILL_DIR/scripts/session-scan.sh"
```

Read `references/learning-capture.md` in every intent (pause skips the scan and the deep pass, not this file). It holds the checklist, the priority table and the Recommendations block. One checklist item applies everywhere: a decision made this session gets exactly one home (an existing block or bullet, else this session's build doc, else `docs/decisions/YYYY-MM-DD-<topic>.md`).

**Apply doc updates at once.** Read the target doc first and prefer extending it to creating a new one; route any new doc from the project's CLAUDE.md. Then list each one under "Applied doc updates": path, what changed and why in a clause, plus the commit SHA and the undo command (`git revert <sha>`, or `git checkout <sha>^ -- <file>`). An "undo X" reply is approval to revert at once. Ship without asking: additive text in a skill, a new skill, a change to a skill's steps, scripts, triggers or defaults, or a hook/plugin change via PR in its repo. A path that needs a code owner's approval still opens its PR and names the approver; it does not hold the wrap. A repo whose CLAUDE.md or AGENTS.md says propose-first for docs wins.

**Held for a go** (propose first, then wait): deleting or retiring a skill, hook, doc, memory entry or index line; rewriting substantial human-authored content; anything private or externally sensitive; and any change that loosens a guard on sends to customers or vendors or on authz to another person's access. When unsure whether a change touches a held topic, hold it.

**Deep pass.** Required in done and pick up for a substantive session: `DEEP_CANDIDATES=1`, commits or PRs or deploys, a long build or investigation, or a compacted window. `DEEP_CANDIDATES=0` alone is never a skip reason (the scan reads only typed turns, so an autonomous session reads as empty). Skip only a trivial session. **A compacted window is never skipped**, and "I captured the lessons from live context" is not a skip reason: the slice agents read the whole transcript from line 1. Work done after an earlier wrap gets its own pass over the later lines. Dispatch agents as `references/deep-pass.md` says.

**Native app only:** in done, pick up and skills checkpoint, sweep the sub-sessions this session opened (`references/sub-session-sweep.md`; pick up sweeps only finished ones and carries running ones to `In flight`); elsewhere skip with no output.

**One status line** in the done, pick up and skills checkpoint output, next to the Recommendations block:
`Wrap: deep pass <ran (<n> agents, lines <a>-<b>) | skipped because <reason>; never "compacted" or "captured from live context"> | sub-sessions <n swept, m already wrapped, k unreadable | none | not the native app> | updates applied <paths or PRs | none>`.
With no recommendations write "No skill/hook/plugin recommendations" (it covers recommendations only).

## Step 5: Worktree and branch state

```bash
GIT_DIR=$(git rev-parse --git-dir); COMMON_DIR=$(git rev-parse --git-common-dir)
if [ "$GIT_DIR" != "$COMMON_DIR" ]; then
  IS_WORKTREE=1; WORKTREE_PATH=$(git rev-parse --show-toplevel); MAIN_PATH=$(dirname "$COMMON_DIR")
  WT_BRANCH=$(git rev-parse --abbrev-ref HEAD); WT_NAME=$(basename "$WORKTREE_PATH")
else
  IS_WORKTREE=0
fi
git fetch origin --prune
# The default branch is not always main: symbolic-ref, then set-head, then probe common names.
DEFAULT_BRANCH=$(git symbolic-ref refs/remotes/origin/HEAD 2>/dev/null | sed 's|^refs/remotes/||')
if [ -z "$DEFAULT_BRANCH" ]; then
  git remote set-head origin -a >/dev/null 2>&1
  DEFAULT_BRANCH=$(git symbolic-ref refs/remotes/origin/HEAD 2>/dev/null | sed 's|^refs/remotes/||')
fi
if [ -z "$DEFAULT_BRANCH" ]; then
  for b in main master trunk; do
    git rev-parse --verify "origin/$b" >/dev/null 2>&1 && { DEFAULT_BRANCH="origin/$b"; break; }
  done
fi
[ -z "$DEFAULT_BRANCH" ] && DEFAULT_BRANCH="origin/main"
git status --short --branch
git rev-list --left-right --count "$DEFAULT_BRANCH"...HEAD
```

## Step 6: Commit, scan, push (every mode, even when nothing was committed)

**Commit.** If the repo has auto-commit hooks, squash this session's `wip` commits into one descriptive commit with [`session-dsp`](../session-dsp/SKILL.md) (its Steps 0.5 to 3: mode detection, the attribution check on a shared branch that stops you sweeping another session's wip, the drafted message), then its Step 4 without the push. Reset and commit stay in one bash call, because the wip hook can fire between turns:

```bash
git reset --soft "$LAST_NONWIP" && git commit -m "$(cat <<'EOF'
<drafted message>
EOF
)"
```

Then `git diff --stat origin/main...HEAD` (three dots) should list only files this session touched. Show the drafted message in the wrap summary and commit: the wrap request is the approval, in worktree and shared mode alike. The one exception: a deploy repo (one whose CLAUDE.md or `docs/deployment.md` names deploy-leg paths) on any branch whose merge or push deploys, such as its default branch. A commit there can deploy, so show the draft and wait for an OK. With no wip commits, a mixed window or no changes, say so and skip the commit, not the push.

**Secret scan before every push in this wrap.** It is the only scan a repo without the wip hook gets:

```bash
python3 "${CLAUDE_SKILL_DIR}/../session-dsp/scripts/scan_secrets.py"
```

It scans each commit not yet on a remote plus anything staged. Exit 0: push. Exit 2: stop; do not push, merge or hand off until the value is removed (and rotated if it was ever pushed) or a known false positive carries `secret-scan: allow`, by amending the commit that added it (a rebase when it is older), never by a new commit on top. Exit 1 or any failure to run (on Windows use `python`): fix the cause, such as the path or the interpreter, and run it again. Never push until a run exits 0. Scan again before any later push, such as the pick up brief commit.

**Push the branch to origin, unconditionally.** A branch that is not on origin cannot be resumed on another machine:

```bash
# A plain push (it sets the upstream on a new branch). Run it alone if your shell guard restricts chains.
git push -u origin HEAD
# Only if rejected as non-fast-forward BECAUSE this wrap squashed commits already pushed, run
# `git push --force-with-lease` as a SEPARATE command, on your own feature branch only. Never force-push
# main. Any other rejection: stop and read it.
BR=$(git rev-parse --abbrev-ref HEAD)
[ "$(git rev-parse HEAD)" = "$(git rev-parse "origin/$BR" 2>/dev/null)" ] || echo "BLOCKED: $BR not level with origin after push; resolve before handoff."
```

## Step 7: Closeout for the intent

If your team tracks work in a task tracker, post a wrap note there at this step before any worktree is removed. Treat tracker calls as fail-soft so they never block closeout.

- **pause**: `references/pause.md` (what to leave, tracker note, and the merge decision for a worktree).
- **pick up**: `references/pick-up.md` (branch on origin, tracker note, recommendations first, then Step 9 writes the prompt).
- **skills checkpoint**: `references/skills-checkpoint.md`. Close nothing.

### If intent is done

Done is not complete while a worktree this conversation touched is still open. `references/done-gate.md` holds the open-items rules.

1. **Applied-updates summary first.** Before any `git worktree remove`, `git branch -d/-D` or `git push origin --delete`, the "Applied doc updates" summary (SHAs and undo lines) is in a message. The transcript is keyed to the worktree path, so the user must see what was written while the window is live.
2. **Open items and held items** (`references/done-gate.md`). If a hard-list or held item exists (deleting or retiring a skill, hook or doc; sends, money, authz): show it with [`go-request`](../go-request/SKILL.md) in one consolidated message, carry out everything not held and push the branch first, end with the leg-1 closing line and stop. Otherwise continue in this same turn. Nothing held ships without an approve.
3. **Ship approved skills and hooks** as `references/done-gate.md` says (open PR, gate checks, merge under repo rules). On a ship failure, stop, keep the worktree and end with `Not ready to archive`.
4. **Close every worktree this conversation touched, merge or discard, and leave all others alone.** "Touched" means created, resumed into, or committed or edited in by this session. Other worktrees belong to other sessions: do not merge, remove or flag them. Before closing one, check that no other session works in it: its branch has commits you did not make, its tip moved after your pick-up handoff, or a session you handed it to started. If so it belongs to that session: do not close it or delete its branch.

Classify each worktree against the default branch, then merge or discard:

```bash
DIRTY=$(git -C "$WORKTREE_PATH" status --porcelain | wc -l | tr -d ' ')
AHEAD=$(git -C "$WORKTREE_PATH" rev-list --count "${DEFAULT_BRANCH}..${WT_BRANCH}" 2>/dev/null || echo "?")
BEHIND=$(git -C "$WORKTREE_PATH" rev-list --count "${WT_BRANCH}..${DEFAULT_BRANCH}" 2>/dev/null || echo "?")
echo "dirty=$DIRTY ahead=$AHEAD behind=$BEHIND"
```

- `dirty=0 ahead=0` : discard. `dirty=0 ahead>0` : merge (fast-forward, or a merge commit when behind>0). `dirty>0` : Step 6 should have committed everything; find out why first.

**Before any removal:**
- Wait for this session's background sub-agents. One inherits the worktree it started in, and `git worktree remove` kills its shell mid-task. Wait for each, or confirm it works outside the worktree.
- Run `git -C "$WORKTREE_PATH" status --ignored --short` and read each `!!` line. A git-ignored folder with the only copy of files (case files, local data, generated outputs) blocks removal until a durable copy is verified by listing it and comparing size and hash. Without that, keep the worktree, name the folder and end with `Not ready to archive`. `node_modules`, `__pycache__` and `.venv` do not count.

**Merge safety.** A merge into any branch of a deploy repo that deploys (default branch or not) is a production deploy when it changes a deploy-leg path: follow your deploy process, not this wrap. Check the changed paths against the repo's CLAUDE.md or `docs/deployment.md` before you merge. A docs-only merge of your own branch needs no extra OK. If any step fails, stop and report; never run destructive cleanup on broken state.

- **Direct merge** into the default branch: `references/done-merge-path.md` holds the guard script. Run it as written; do not run `git worktree remove` or `git branch -d` from memory.
- **PR-protected default branch** (push rejected with `GH013`): integrate by a merged PR, `references/done-pr-merge-path.md`. Do not leave the PR open: merging it is the integration.
- **Discard** (nothing to merge): `references/done-discard-path.md`.

After closeout run `git worktree list`: every worktree this conversation touched is gone and its branch deleted. Other worktrees listed are expected. Stop if any command fails, and end that stop report with `Not ready to archive: <why>`.

## Step 8: Close this session's browser tabs (pick up and done only)

Only when the session drove the Claude-in-Chrome extension (`mcp__claude-in-chrome__tabs_*` tools exist and were used); otherwise skip silently. Read `references/close-browser-tabs.md` and close the tabs it lists, so the tab group is not orphaned. Pause skips this.

## Step 9: Final handoff

Write in the reader's output style; the closing lines below are fixed strings, never reworded. A list the reader asked for as one item per line goes in a Markdown numbered list, not a fenced block; fenced blocks are only for text to copy, such as the resume prompt.

**Timers.** Each dated action the wrap promises (a checkout to remove after a lock date, a check on a date) gets a durable timer in this same turn, with its id printed beside it; with none, print `NO TIMER: <why>`. Write the timer message so the receiving session can act alone. A date in prose is not a timer.

- **done**: state the outcome, the worktree disposition and any deploy state, then the status line from Step 4 and the Recommendations block. Details and the full archive conditions are in `references/closing-lines.md`. The closing line is the last line of the message, with nothing after it:
  - `Next session starts fresh.` : leg 1, the wrap's first message when it waits for a reply.
  - `You can archive this conversation now.` : only when every condition in `references/closing-lines.md` holds.
  - `Not ready to archive: <the open item, in a few words>.` : anything else.
  The last body line before the closing line is `Follow-ups: none` or one entry per item.
- **pause**: a short recap of what was pushed, what docs were captured, what you wait on, and the exact next action. No resume prompt.
- **skills checkpoint**: the status line, the Recommendations block, one line on branch state, then exactly `Skills checkpoint done. This window stays open.` No archive line, no resume prompt.
- **wrap all**: this window's own closing line comes last, after the sweep report (`references/wrap-all.md`, step 5).
- **pick up**: Read `references/pick-up.md` again now, from its heading "Step 9: the pick up resume prompt" on. It holds the template, the Read-first, Verify and Do NOT lines and the GO block. Do not write the prompt from memory.
