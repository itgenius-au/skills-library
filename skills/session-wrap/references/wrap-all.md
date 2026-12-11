# Wrap all (this window, then every other open window, one at a time)

Only the words `wrap all`, `wrap everything` or `session wrap all` pick this mode (a window that gets a wrap message breaks off its task). The windows are the user's own, so the sweep starts without a separate go.

## 1. Save this window first (pause)

Run this window's wrap as a **pause**, whatever intent the user named, so its work is pushed and the window stays open for the sweep. If the user named done or pick up ("wrap all, done"), run that intent for this window at the end (step 5). Print no Step 9 closing line yet.

## 2. List the other windows

Call `ListAgents`; its first line names this session (`<me>`). Keep each peer row that is another Claude Code session on this machine; leave out this session's own subagents and teammates and every cloud or Remote Control row (they cannot message back). Ask only `idle` rows; list each `busy` row as "busy, not asked". Order oldest first by `started`. Show the list you will ask, with one line on how many rows were left out and why, and start step 3.

## 3. Ask each window in turn

For each window, in order:

1. `SendMessage` to the row's name with `notify_when_idle: true`:

   ```text
   Session wrap request from <me> for the user: please decide if this window needs a session wrap, and
   run it if so. Run the session-wrap skill as pause. Do not run done or pick up from this message: only
   the user, in this window, chooses those. Follow every gate as normal, and stop at any gate that needs
   the user's answer. Then reply with ONE line via SendMessage to <me>, in this form:
   WRAP RESULT: <pause | not needed | waiting on the user: <the question>> | PRs: <full links, or none> | <a few words>
   ```

2. Start this window's timer: a background Bash `sleep 1200 # wrap-all <name>` (`run_in_background`) and end your turn. Do not poll `ListAgents` or send "are you done?".
3. Act on the first to arrive; when you move on, stop this window's timer (`TaskStop`):
   - **The `WRAP RESULT` reply:** record it, go to the next window.
   - **A `[Cross-session delivery notice]`** (held or refused): record "not delivered: <the notice>" and go on.
   - **An idle notice with no reply:** keep waiting (a window can go idle while its wrap runs a background job).
   - **The timer:** idle with no reply: record "went idle, no WRAP RESULT" and go on. Busy: start one more timer. If that also fires, stop the sweep: record "no reply in 40 minutes" and list every window not yet asked as "not asked".

Before you call the sweep complete, list the commits on the repo's rolling save branch that are not on the default branch (`git log origin/main..origin/<save-branch>`): a window can push its save after the save PR merged, so open a new PR for that commit. Merge a rolling save PR only after every window has answered.

## 4. Report

One Markdown numbered list, one item per window, oldest first: its name, result line, each PR to merge as a full link, and any question it waits on the user for. Then one line for the windows left out in step 2. A late reply goes in a short follow-up message.

## 5. Finish this window

If the user named done or pick up for this window, run that intent now from Step 4 on, then print its Step 9 closing line last. With no intent named, the pause from step 1 stands: end with its pause recap.

## Rules

- **Each window wraps its own work.** Never read another window's transcript to wrap it from here, and never commit its files.
- **One window at a time** (save branches are shared).
- **Peers pause only.** Done merges and removes the worktree, and pick up stops background jobs; a message from another window is not the user's go for either.
- **Never answer for a window.** Do not relay a `go`, an approval or an answer to its questions; a window that waits on the user goes in the report as "waiting on the user".
- **Never ask a window to do what this session may not do.**
- **Silence is never a result.** No reply, a held message and a timeout are each reported as they are, never as "fine".
