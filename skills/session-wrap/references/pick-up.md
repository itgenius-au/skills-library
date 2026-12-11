# Pick up: the Step 7 handoff rules and the Step 9 resume prompt

## Contents

- [Pick up at the START of a session means resume](#pick-up-at-the-start-of-a-session-means-resume)
- [Step 7: if intent is pick up](#step-7-if-intent-is-pick-up)
- [Step 9: the pick up resume prompt](#step-9-the-pick-up-resume-prompt)

## Pick up at the START of a session means resume

When a session's first message is "pick up" (or "pickup") followed by an instruction to re-read a thread or continue open items, the user is resuming earlier work: do the work, do not run this wrap. First check that no other session already took the brief. Run `git fetch origin --prune`, then list the branches a session makes for the prompt's worktree name `<name>`:
`git branch -r --list 'origin/worktree-<name>' 'origin/worktree-<name>-[0-9]*' 'origin/wt/<name>' 'origin/wt/<name>-[0-9]*' 'origin/codex/<name>' 'origin/codex/<name>-[0-9]*'`.
Count a `-N` name only when everything after the last hyphen is digits. Stop and report before anything else when:

- the branch the prompt's `Worktree` line hands off has commits after the prompt's `Read first` commit (`git log --oneline <that sha>..origin/<branch>` prints lines);
- that branch is gone from origin (`git rev-parse --verify -q origin/<branch>` fails): another session may have closed it out, or it was never pushed;
- a counted branch other than it has a commit newer than the `Read first` commit.

A `Worktree` line of `none yet` hands off no branch, so only the last test applies. If the fetch fails, the prompt names no worktree or `Read first` is `none`, say in your first report that the check did not run, then go on. With `Read first` and `Verify` lines, read the brief at that branch and commit, check each `Verify` value live and report drift before acting. Re-dispatch a handed-over subagent only for the part its output does not cover.

## Step 7: if intent is pick up

Non-destructive: leave the worktree and branch mounted; do not clean up, merge or delete them. **The branch must be on origin before you hand off** (Step 6 pushed it; if its verify printed `BLOCKED`, fix that and re-verify `HEAD == origin/<branch>`).

**Portable by default.** The user resumes most pick ups on ANOTHER machine or login: write every prompt to run anywhere and do not ask where it will run. Pin a step to this machine or login only when it needs a local service, database, process or tunnel; a desktop-app tool, connector or device only this machine has; files that cannot go to git or private storage; sudo or files only this Linux user can read when the copy below fails; or something only one claude.ai or agent account can see (this pins the account, not a machine).

NOT reasons to pin, because the wrap moves them first: the worktree and branch; absolute paths; uncommitted work (commit it; a file still uncommitted is `not carried (local only)` on `In flight`); private non-git state a portable step reads (copy it to the project's private storage after a secret scan, confirm the file count at the destination and name the location; a failed or partial copy pins the steps that read it with `copy failed: <why>`); timers bound to this session (see Timers); secrets (each login fetches them from the secret manager; never copy a secret file); this window's context (the brief carries it). If a small change makes a step portable, make it.

Write the prompt's `Where:` line in one of four forms: `Where: any machine or login (portable).` | `Where: step <n>[, <m>] needs <machine>[ as <linux-user>] (<why>); every other step runs anywhere.` | `Where: every step needs <machine>[ as <linux-user>] (<why>).` | `Where: step <n> needs the <account> account (<why>), on any machine; every other step runs anywhere.` (a session cannot test its account, so the last form has no stop line: the next session asks the user to confirm it). Put portable steps first. Leave out three accidental pins: this machine or Linux user in the first line or a header; a login or Remote Control tile you did not check live this session; local plugin-cache paths (name the skill on the `Skills to invoke` line instead).

**Task tracker (optional).** If your team tracks work in a task tracker, post a wrap note there stating what is done, what is left, and the next step. Context-full: emit the resume prompt first. Never block closeout on a tracker error.

**Recommendations ship first, the prompt last** (it describes the state after this window stops). Ship-without-asking items ship this turn, then emit the prompt; a build is carried forward as a next step. Held recommendations pending: present the block, end your turn and say the prompt follows once every item is dispositioned ("defer" carries the item forward as a next step). Context full: do not wait; defer every recommendation, emit the prompt now with the block under it, and if the user approves an item later, ship it and emit the prompt again.

**After the handoff this window does not write to the handed-off worktree or branch** (the next session owns them). Further work goes in a NEW worktree from `origin/<default>`; if it changes what the prompt says, emit the full prompt again and say it replaces the earlier one.

**Timers.** A timer bound to THIS window dies when the session is archived. List every one in `In flight` (id, fire time, what its message does, which window owns the job). Move a job that goes to the next session to a fresh-session scheduled alarm first, and turn the old timer off only once the alarm is confirmed. No alarm possible: print `NO TIMER: <why>`. If the user asks for an alarm to pick this up later, set a durable scheduled check after Step 9 with the final prompt as the resume text.

**Stop background tasks tied to the handed-off branch or PR before the handoff** (a merge loop such as `gate-merge.sh`, a CI or deploy watcher) with `TaskStop`, say in the prompt that it is stopped, and make restarting it the next session's job. Never start a new one on it.

**An orchestrator whose peer sessions will not move:** `SendMessage` each peer (names from `ListAgents`) one request with a ~20-minute limit: push every branch (WIP and draft PRs are fine; no money writes, flips or code merges); stop or note every background agent or loop with how to restart it; reply with ONE compact PII-free hand-off per in-flight item (what, branch or PR or sha, state, next step, deadline, open decisions, any machine-only file). Merge the replies into one hand-off doc in the shared repo and point the prompt at it.

**Hand-over while the old window still works.** Exactly one session owns the work at any moment. The new session first sends the old window one `SendMessage` naming the user's hand-over words and time, asking it to stop everything that can act or write (sub-agents, merge loops, watchers, background shells), flip, deploy, merge, commit, push or write to nothing live again, and reply with (a) `STOPPED`, (b) what it did after a named time, (c) unfinished work with branch, worktree and state, (d) planned command lines and counts the handoff file lacks, (e) whether the shared worktree has uncommitted changes. The old window complies at once and goes idle; the new session acts only after `STOPPED` (no reply: ask the user). Later work in the old window goes in a new worktree, and a merge that triggers a deploy is timed so it does not block the new owner.

## Step 9: the pick up resume prompt

**Precondition:** the branch (and the brief commit, if one was made) is on origin with `HEAD == origin/<branch>`, and every recommendation is dispositioned (a context-full pick up defers them all). Put one line in the prose above the block: start the new session only after this window stops working. The prose also carries the Step 4 status line and a one-line next-session model suggestion (tier and effort, graded against the remaining work). Keep the model line out of the block: the block is fed verbatim to the next session. On request, pass the filled prompt to a new background session as this window's last action.

**Fill the template, never compose from memory.** Read this section in the same turn, then fill it line by line. Print it as ONE fenced block, never a Markdown quote (a quote carries its markers and loses lines).

**Worktree line: repo and branch first; the rebuild is the main path.** The next session usually runs on another machine, where this machine's paths do not exist, so the template's `Worktree` line names `<owner/repo>` and the branch and carries the rebuild and its two prior cases (a worktree on the branch already exists in this login's checkout: enter it, never another Linux user's; a local branch exists with no worktree). Name an absolute path only for a worktree the prompt asks this machine's user to close. **The first line must not build the worktree from `main`:** build it from `origin/<branch>` as the Worktree line says, never from the default branch.

**Pinned steps name the machine.** On a step "Portable by default" pins, name the machine and add `If this is not <machine>, run session-wrap in pick up mode for the steps left, then stop before this step.` For a Linux user: `If this session does not run as <linux-user> (check with id -un), run session-wrap in pick up mode for the steps left, then stop before this step.` When every step is pinned, put the stop line under `Where:`, worded `before any step`. Never add a stop line for a step the wrap could make portable.

**What the handover must carry** (write "none" rather than dropping a line; all of it goes in the saved brief):

- **Read first:** the brief's path, branch and the commit that holds it, or `none` and why.
- **Not live yet:** work fixed in source but not live, per layer (branch vs deployed service, JSON vs live form). "Fixed" is false if only the source changed.
- **Blocked on:** only what truly needs the person: a fact, access or decision only they have, or an authz, data, secret or external-comms write their go did not cover. Who owes what, since when.
- **Will do:** a routine call where this session has a recommendation (accept or merge a teammate's PR, leave an opt-in hook off): `Will do: <action> (<why>)`. The next session acts through its usual skill and gates and reports once; it does not re-ask. Never a money, authz, data, secret, migration, delete or external-comms write, or a merge that deploys: those stay `Blocked on`, or go in a GO block.
- **Do NOT:** decisions the next session must not undo, each ending `(person's ruling, <date>)` or `(agent limit, <date>)`. A request the person made that the agent declined is an OPEN decision: list it under `Blocked on`.
- **Corrected:** beliefs this session held that proved wrong, and the truth.
- **In flight:** every subagent (what it owned, finished or failed, where its findings are saved), background job (check its output; say if a rerun is safe), timer, and outward item left mid-flight (unsent draft, unanswered mention, pending approval) with its ID; in the native app, each unswept sub-session (id and title).
- **Subagent assignments:** for each unfinished subagent, the goal, scope, files or items it owns, model and what it finished. Long ones go in the saved brief.
- **Verify:** the live values the next session checks before acting (PR head SHA and state, task status, deploy revision, last reply in a thread you wait on), and that it reports drift first. When a next step merges a PR, add the brief's UTC time and the commands `git fetch origin`, then `git log origin/main --since=<brief UTC time> -- <the PR's paths>` and `gh pr list --state merged --search <task gid>`, to check for overlapping merges right before it.
- **Parallel work:** what this session saw or `none seen from this login`, plus the check the next session runs before its first write (the template line holds it).

Bank subagent reports early: a read-only subagent cannot write files, so save each report when it arrives in a folder beside the saved brief (same name without `.md`). Never commit customer data, personal data or a secret: keep such a report outside the repo and say in `In flight` that it was not carried.

**Every work step after step 1 says who asked:** `(person's ask, <date>)`, `(proposed by a session, <date>; go <date>)`, or `(proposed by a session, <date>)`. Keep the tag a prior brief gave: never turn a proposal into an ask.

**Step 1 is always the same: bring the branch up to date with main.** On a shared or pushed branch (or where force-push is not allowed) it is `git fetch origin`, then `git merge origin/main`; on conflict `git merge --abort` and flag it. Use `git rebase origin/main` (abort on conflict, never force) only for a private, unshared branch. Never rebase a branch a deploy clone tracks by fast-forward: merge `origin/main` instead, or skip when 0 behind. When the branch's work is already squash-merged to main, restart it: confirm the old tip's content is on main, `git checkout -B <branch> origin/main`, then before the first push `git merge -s ours origin/<branch> -m "merge: record old tip (already on main)"`, which makes the push a fast-forward.

**Read-back test, then save the brief.** Re-read the block as a stranger: could you act without asking a question it could have answered? Name, outside the block, anything NOT captured. Then write the full brief to the first of these that exists: the orchestrator's one hand-off doc; the doc the repo's start-up instructions name; this work's runbook or plan; else `docs/handoffs/YYYY-MM-DD-<branch-slug>.md` (never a shared file the repo does not name). Commit it with any saved reports, run the Step 6 secret scan again (exit 2: amend that commit, never add one on top), push and re-verify `HEAD == origin/<branch>`. The printed `Read first` names the branch AND the commit's short SHA: a resume that reads the default branch would find an older entry. Never commit the brief on the default branch: in single mode there, skip the save and print `Read first: none (on the default branch, nothing saved)`. If the push is refused, print `Read first: none (save refused: <the error>)`, say the brief exists only in this message, and write long assignments in full in the block. A failed save never withholds the prompt.

**A go for work in the next session: add a GO block** after the State lines and before "Next steps". It quotes the user's exact words and the UTC time; says what the go covers and does NOT cover (other writes, charges, merges, deletions, customer messages); makes the user's condition the first numbered step (the branch update then becomes step 2); tells the next session to check for a pause set after that time; and for money, authz, data, a migration or external comms, says it lapses 60 minutes after the go, after which a fresh go is asked in that chat.

```text
GO: "<the user's exact words>" (<UTC date and time>).
Covers: <the work the go covers>.
Does NOT cover: <other writes, charges, merges, deletions, customer messages>.
Condition: <the user's condition> is the first numbered step below.
Before you act: check for a pause set after that time. If one holds, ask the user in this chat.
Expires: <UTC time 60 minutes after the go> for money, authz, data, migration or external comms; after that, ask for a fresh go in this chat before the first such write.
```

**The last line is the safe-to-close verdict.** After the prompt block, end with `Safe to close this window.` or `Not safe to close yet: <what still runs, in a few words>. I will say when it is safe.`, as `references/closing-lines.md` ("Pick up") sets out, then send `Safe to close this window now.` once a `Not safe` case clears.

**Which block.** When the brief is saved, print the SHORT block (about 15 lines; the brief holds the rest). When `Read first` is `none`, print the full block: worktree mode keeps the `Worktree` and `State` lines, single mode (no worktree) drops the `Worktree` line and writes `State: <what is deployed, what branch>.`; in single mode on the default branch step 1 adds "skip if already on main". A GO block goes before `Next steps`.

SHORT block (brief saved):

```text
Pick up from <date> session in <project>[ using worktree <wt-name>, built from origin/<branch> as the Worktree line says (not from the default branch; push no new branch)].
Where: <one of the four forms>.
<only when every step needs one machine: If this is not <machine>[, or this session does not run as <linux-user> (check with id -un)], stop and tell the user before any step.>
Read first: <handoff doc path> on origin/<branch> @ <short sha>. Read it in full before you act: it holds State, Not live yet, Blocked on, Will do, Corrected, In flight and Subagent assignments.
Worktree: <owner/repo> branch <branch>. Rebuild it here: git fetch origin <branch>, then from this machine's main checkout of <owner/repo> (clone it if there is none) git worktree add -b <branch> .claude/worktrees/<wt-name> origin/<branch> (without -b if a local <branch> exists), then EnterWorktree(path: <the new absolute path>). If git worktree list there already shows a worktree on <branch>, enter it instead (report drift from origin/<branch> before step 1). If a local <branch> exists and git merge-base --is-ancestor <branch> origin/<branch> succeeds, git branch -f <branch> origin/<branch> first; otherwise report its extra commits and change nothing. Or none.
Decisions: <IDs written this session, or none>.
Do NOT: <decisions not to undo, each ending (person's ruling, date) or (agent limit, date), or none>.
Verify: <PR head + state, task status, deploy revision; or none>. Check each live and report any drift before acting on this brief; re-dispatch a subagent only for what its output lacks.
Parallel work: <what this session saw, or none seen from this login>. Before the first write, check open PRs and PRs merged since this brief on the same paths, open tracker issues or tasks on the same subject, ListAgents and running deploys; name any check you cannot run. If anyone is on the same work: SendMessage a session on this login, otherwise tell the user what overlaps (comment on their task or PR only on the user's go); agree who runs which step.
Next steps:
1. Bring the branch up to date with main: git fetch origin && git merge origin/main. On conflict, git merge --abort and flag it - do not force.
2. <highest priority> (<who asked: person's ask, date | proposed by a session, date>)
3. <second priority>
Skills to invoke by name (repo-local or plugin): <each skill the next session must load with the Skill tool, and whether it is repo-local or from a plugin; or none>.
Standing rules: <rules the user set that still apply, each with its date; or none>.
```

FULL block (nothing saved): the SHORT block with `Read first: none (<why>).` in place of the pointer text, these lines after its `Worktree` line (single mode has no `Worktree` line), and the two lines under it after the numbered `Next steps` list (there the `Decisions` line of the SHORT block is dropped):

```text
State: <owner/repo> branch <branch> on origin - <commits ahead>, <clean/dirty>.
Deployed: <what is live, if any>.
Not live yet: <fixed in source but not yet deployed / synced / re-rendered, or none>.
Blocked on: <only what needs the person: who owes what, since when, or none>.
Will do: <routine call with a recommendation, as `<action> (<why>)`, or none>. Act on each through its usual skill and report once; do not re-ask. If one turns out to be a money, authz, data, secret, delete or external-comms write, or a merge that deploys, stop and ask instead.
Corrected: <beliefs proved wrong this session and the truth, or none>.
In flight: <subagents + report paths, background jobs (check the output), timers, outward items with IDs, or none>.
Subagent assignments: <per unfinished subagent: goal, scope, files it owns, model, what it finished; or none>.
```

```text
Reference: <plan or doc, if any>
Decisions: <IDs written this session, or none>
```

`Skills to invoke by name` lists each skill the next session must load with the Skill tool, by exact name: a prompt that only says "see the doc" leads a fresh session to read SKILL.md as a file and skip its steps. `Standing rules` lists the user's rules that outlive this window, each dated: a rule said only in chat is unknown to a new session.

Keep every handoff short enough that another engineer, or your next session, can resume without reading the whole conversation. The copyable prompt is one unbroken block, not split across prose.
