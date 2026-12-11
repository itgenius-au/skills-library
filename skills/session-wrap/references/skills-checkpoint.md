# Skills checkpoint (intent: closes nothing)

Run Steps 0 to 4 in full, Steps 5 and 6 only if the sweep changed files, skip Steps 7 and 8, finish at Step 9. It is the done wrap's learning capture without its closeout, for a window that stays open.

1. **Scan and deep pass** exactly as in done. The deep pass is required: the user asked for the review by name, so the "trivial session" skip does not apply. Then the sub-session sweep.
2. **Apply and recommend.** Apply the doc and skill lessons (SKILL.md, Step 4), print the Step 4 status line and the Recommendations block (or "No skill/hook/plugin recommendations").
3. **Make the edits durable, and only that.** If the sweep changed files, run Steps 5 and 6 as pause does (commit, scan, push); the worktree stays mounted. If nothing changed, skip both.
4. **Close nothing.** No worktree closeout, merge, tracker wrap comment or stage move, no browser-tab cleanup, no resume prompt, no archive line.
5. **Ship without asking, hold only the held items.** Ship-without-asking items ship in this turn as in the done path; held items ship on the reply. Shipping closes nothing.
6. **Checkpoint line (long-running chats).** Review only the turns after the last `Skills checkpoint:` line in this conversation (an older `Skill sweep checkpoint:` line counts); with none, review the whole session. End the closing message with `Skills checkpoint: <YYYY-MM-DD HH:MM UTC>` (or your local timezone). If those turns hold no new lesson, say so in one line, open no PR and still write the line.

Step 9 gives the closing message.
