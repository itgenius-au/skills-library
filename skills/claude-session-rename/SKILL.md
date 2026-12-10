---
name: claude-session-rename
description: "Rename a Claude Code session safely and repair sessions lost after a UI rename. Triggers on: rename session, No conversation found with session ID, session lost after rename, orphan title stub."
---

# Claude session rename

## When to use

- You want to rename a session and you are not sure the UI will write the title in the right place.
- A session shows in the history list but fails to open with `No conversation found with session ID: <id>`.
- Sessions looked lost after a rename, a restart or a worktree clean-up.

## The symptom and the cause

Claude Code keeps each transcript at `~/.claude/projects/<working-directory-slug>/<session-id>.jsonl`. A rename is one `custom-title` line appended to that transcript. The UI writes that line into the folder of the workspace that is open at the time, not the folder that holds the transcript.

Rename a worktree session while the parent workspace is open and the title lands in the parent's folder as a one-line file with no messages (a stub):

```json
{"type":"custom-title","sessionId":"...","customTitle":"Some Title"}
```

The history list reads the stub, shows the title, finds no messages, and fails with `No conversation found with session ID`. The real transcript is untouched. It is stranded in another folder.

**Never diagnose this as data loss before checking for a stub.** Run `--list-orphans` first. A restart does not delete anything: it closes the live tabs and forces a reopen from the history list, which is where the stubs show up.

## Commands

The script is `scripts/claude_session_rename.py` in this skill's folder. It uses only the Python standard library and reads `~/.claude/projects` (or `$CLAUDE_CONFIG_DIR/projects`, or the folder you pass with `--projects-dir`). Run it from the skill folder, or give the full path.

- Rename by session id, wherever the transcript is:
  `python3 scripts/claude_session_rename.py <session-id> "New Title"`
  An unknown id exits non-zero with `error: no transcript found for session <id>`. An id that has only stubs exits non-zero with `only title stubs`: the conversation is not on this machine.
- Rename the current session. The id comes from the `CLAUDE_CODE_SESSION_ID` environment variable:
  `python3 scripts/claude_session_rename.py --self "New Title"`
  If the variable is not set (old CLI, cloud), it exits with code 3 and prints `skip: CLAUDE_CODE_SESSION_ID not set` on stderr. Treat code 3 as a skip, not a failure.
- Show the current title. It reads the last `custom-title` line of the real transcript, or prints `(none)`. It changes nothing:
  `python3 scripts/claude_session_rename.py --show <session-id>` or `--show --self`
- A rename to the title the session already has prints `unchanged` and appends nothing, unless a newer automatic `ai-title` line hides it: then it appends the title again and prints `re-applied`. After a resume or compaction Claude Code reads the title from the end of the file, so a title written long ago stops showing. You can wire `--heal-file <transcript>` to a `SessionStart` hook (`resume`, `compact`) to re-apply it automatically.
- List stubs and where each real transcript is:
  `python3 scripts/claude_session_rename.py --list-orphans`
- Repair. This is a dry run by default and prints what it would do:
  `python3 scripts/claude_session_rename.py --repair-orphans`
  Write the changes with `--apply`:
  `python3 scripts/claude_session_rename.py --repair-orphans --apply`
  It appends the stub's title to the real transcript and moves the stub to `projects/_orphaned-title-stubs/`. It deletes nothing and never overwrites an earlier archived stub. A stub with no real transcript on this machine is left in place and reported. If the real transcript already has a different title, the stub is also left in place and reported as a `CONFLICT`: pick the title with the rename command.
- Find the folder to reopen a session from:
  `python3 scripts/claude_session_rename.py --where [search]`

To reopen a stranded session, `cd` to the worktree it ran in, then run `claude --resume <session-id>`. If the worktree was since cleaned up, recreate the empty directory first. The transcript is still there.

Renaming from the UI in the wrong workspace keeps making new stubs. Rename with the script, not the UI, for worktree sessions. A rename by script updates an open VS Code tab title immediately, with no reopen needed.

## Symlink bridge (manual, advanced)

Use only when you want an intact worktree session to appear in the parent workspace's history list. That list only scans the open workspace's own folder.

**Warning: this is a one-way migration.** On the next resume the harness rewrites the transcript and REPLACES the symlink with a real file, and removes the original in the worktree's folder. Never leave a second symlink elsewhere that points at the old path: it will dangle.

1. Find the session's launch directory: the first `cwd` recorded in the transcript. It is not always the folder the transcript sits in.
2. In the project folder for that launch directory (`~/.claude/projects/<slug>/`), make a symlink to `<session-id>.jsonl`. If a `<session-id>` state folder exists, link it too. After a mid-session worktree switch it can sit in a different folder than the transcript.
3. Open the parent workspace and resume the session from its history list.
4. The resumed session's working directory is the workspace root, not the worktree. Its first instruction should be to re-enter the worktree.

Bridge titled sessions only. Untitled ones just add noise to the picker.

## Failure paths

- `--apply` appends a line to a real transcript, then moves the stub. If it stops between the two, the stub is still in place and the repair can be run again. The title line is the same, so a second run adds one more identical title line and nothing else.
- Any non-zero exit prints the reason on stderr. Do not report success after one.
