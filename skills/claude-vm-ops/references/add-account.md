## Branch: add a Remote Control account (a new person or agent)

Use this to give a person or agent their own Claude Code server on a VM (see
[`docs/claude-code-vm-setup-spec.md`](../../../docs/claude-code-vm-setup-spec.md)).
Skip Steps 1-5. Creating a login for another person is an access change: get the owner's go first,
and name the sudo choice in the ask.

1. **Measure the box.** Run Step 1, and read the memory budget in your VM runbook. Find the Claude Code
   binary: a shared `/usr/bin/claude`, or none. On a VM with no shared copy (an account or agent VM
   that holds its own version on purpose), install a copy for the new user only, with the native
   installer as that user. Never replace another account's held copy.
2. **Create the user** with `useradd -m`. Give sudo only on the owner's go, through one file in
   `/etc/sudoers.d/` checked with `visudo -cf` before you move it in place.
3. **Pick the start folder now.** Use the person's or project's repository, cloned under `~/projects/`.
   Use a folder name no other account's start folder uses (one person with several logins gets one
   folder each): hosts that shared a folder name showed offline in the claude.ai web picker
   ("Other gotchas"). Changing it later registers a new environment and drops every attached chat.
   If the repo is not ready, clone what exists and let them push to it later.
4. **Pre-answer the first-run prompts** as that user: `remoteDialogSeen: true`,
   `hasCompletedOnboarding: true` and folder trust in `~/.claude.json`, and
   `skipDangerousModePermissionPrompt: true` in `~/.claude/settings.json`. Without
   `remoteDialogSeen` the server connects but never registers. If a settings file is locked
   (`chattr +i`), read it and skip the write when the key is already set.
5. **Write the unit** `claude-remote-control-<name>.service`: copy a peer unit's start command
   (`--name`, `--permission-mode`, `--capacity`, and `--chrome` only if that binary has the flag:
   check `remote-control --help`), and set `MemoryLow`, `MemoryHigh`, `MemoryMax` and
   `OOMPolicy=continue` within the budget. Enable it, but do not start it before the sign-in.
6. **Sign in by link** (Step 5 of `references/relogin.md`). The person
   picks the org that includes Claude Code. Check `claude auth status`.
7. **Start the unit** and read its journal for `Connected` and the environment id. Give the person
   the tile name.
8. **Finish the account:** git name and email; `gh auth login` by device code (the person enters the
   code at github.com/login/device); the desired plugins at user scope; and any companion CLI logins
   (such as Codex) required by your runbook (owner gate). Check the git identity with one
   `git commit` in a temporary repo as that user. Then record the account in your VM runbook, with
   its sign-in date, and offer the re-login reminder ("Branch: sign-in due soon", step 6 in
   `references/relogin.md`).
9. **Put `uv` (and any user-level helper wrappers) in `~/.local/bin`** (after plugins); without them,
   skills and repo docs that call them exit 127 on that account.
   - `command -v pipx` first; with no `pipx`, `apt install pipx` is a root install (owner's go). As
     that user, `pipx install uv`.
   - Read the PATH the sessions get, not a login shell's:
     `sudo -n cat /proc/<remote-control pid>/environ | tr '\0' '\n' | grep ^PATH=`. If `~/.local/bin`
     is missing, APPEND `:/home/<user>/.local/bin` to the unit's current PATH (edit its
     `Environment=PATH=` line or copy the peer unit's full PATH); put it last so a `~/.local/bin/claude`
     shadow copy never wins. Then `sudo -n systemctl daemon-reload` and restart the unit (its
     sessions end: pick a quiet time).
   - Test under that PATH:
     `sudo -n -u <user> env -i HOME=/home/<user> PATH=<the unit PATH> bash -c 'command -v uv'`.
