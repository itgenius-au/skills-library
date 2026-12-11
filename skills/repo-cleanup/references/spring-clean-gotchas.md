# Gotchas from the first run

Evidence: the first full run, one account on a shared agent VM (124 worktrees across a parent repo and its child repos). Referenced from step 7 of `spring-clean-worktrees.md`.

- **On macOS the process check needs `lsof`;** without a process list every row is `UNKNOWN`. Processes of other accounts: only their command line is checked (their working folders are not readable).
- **Read the whole closeout section of a sync log:** a `tail` on a combined log hid which worktrees the sync removed.
- **An uncommitted redaction is still a dirty worktree.** Review worktrees that held only a redaction a later PR had landed went through the DIRTY batch: proof first, then the user's go per worktree.
- **A key file in a shared temp folder has a writer.** Find the code that writes it before you remove it, or it comes back; before removing a copy check that no process has it open, has its folder as cwd, or names it in its environment.
- **Compare key ids, never key material.** A committed key can sit on a default branch for months: scan the default branch, not only the dirty diffs, with a positive control on a line you know holds a key pattern. Rotation and history are the owner's decision.
- **The plugin cache grows without limit** (11 GB on one account): report it, never prune it during the sweep. Local job folders outlive their archived threads: report the count; removal is the user's call.
