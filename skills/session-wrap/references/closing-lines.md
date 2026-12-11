# Step 9: the closing lines (done and pick up)

The closing line is the LAST line of a done message: nothing after it, no open threads, no sign-off. Any warm close goes in the body above it; open work goes on the Follow-ups list. Re-read your final line before sending. In wrap all, this window prints no closing line until the sweep report is done (`references/wrap-all.md`, step 5). The lines are fixed strings; do not reword them.

- **Leg 1** (the wrap's first message, when it waits for a reply on a held item or a hard-list follow-up): end with `Next session starts fresh.` The work is pushed and docs are captured, but this conversation still has work to do. Only this message uses this line. Put the reply prompt above it.
- **Final, complete:** end with `You can archive this conversation now.` Write it only when all of these hold:
  - every held item is dispositioned and carried through (a declined item counts; a deferred one, and a hook or plugin build, is a Follow-ups item);
  - every Follow-ups item is done, dropped on the user's word, running in a started session the body names, or (a read-only check that is the whole job) handed to a one-shot scheduled check;
  - every approved ship PR and the worktree's integration PR shows `MERGED`. Exceptions, each named in the body with its owner: a skill PR waiting only on a code owner's approval, and the integration PR of a worktree now owned by another session;
  - every worktree this conversation touched is closed, or owned by another session the body names;
  - no dated step waits on a person resuming this conversation (a reminder that only pushes a prompt starts no session: name the step, who starts it and what happens if nobody does, then use the line below);
  - any linked tracker task is up to date (or there is no task);
  - nothing came up that needs the user to act or decide here.

  A follow-up written in a doc, runbook or task tracker still blocks it; fail-soft tracker warnings do not (list them in the body). The last body line before the closing block is `Follow-ups: none`, or one entry per item (`<item> running in <session>`, `<item> handed to <check id or owner>`); with a `Session Wrap done` marker the Follow-ups line goes above it and only the closing line follows. A one-leg wrap is a final message too.
- **Final, not complete:** never write the archive line. Name each open item in the body, then end with `Not ready to archive: <the open item, in a few words>.` (a ship failed, a PR is open, a check is red, a follow-up has no started session, a question needs the user).
- **Pick up (the last line after the resume prompt):** a pick up wrap ends with one of two fixed lines, printed after the prompt block and the prose that belongs to it, with nothing after them:
  - `Safe to close this window.` when none of the cases below holds.
  - `Not safe to close yet: <what still runs, in a few words>. I will say when it is safe.` when any one holds:
    - a subagent or background job this window started still runs;
    - a Monitor or watcher this window owns still runs and the prompt tells the next window to start its own (stop it with `TaskStop` first, or say it stops with this window);
    - a commit, or the brief commit, is not pushed, or its push was not read back (`HEAD == origin/<branch>`);
    - a PR check the brief depends on is still running.

  Re-check these cases right before you print the line. After a `Not safe` line, send one short message `Safe to close this window now.` when the last case clears, and no other output.
