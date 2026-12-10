## Branch: "Claude Code on your computer needs to sign in again"

## Contents

Sign in again (checks 1-7) · Branch: sign-in due soon (re-login before the wipe)

claude.ai shows this when one account's OAuth token refresh is rejected. Claude Code then empties that account's `~/.claude/.credentials.json` and every process of that account fails with "OAuth session expired and could not be refreshed". Skip the main Steps 1-5. Stay read-only and never print token values.

**Likely cause (not proven).** A refresh token expires about 4 weeks after the login that made it and renewals do not extend it; about 8 hours after it expires the next access-token renewal fails and the wipe follows. So the wipe can be predicted from `refreshTokenExpiresAt` and prevented by a same-account re-login before it ("Branch: sign-in due soon"). A wipe can also come with a valid `refresh_expires`: a date that is not due is no proof against a wipe.

**A task-poller log's `logged out` is not proof.** Automated pollers that run `claude auth status` with a 30 s timeout and treat a timeout as "logged out" log `logged out: no sessions started` on a starved box while the token still reads `OK`. Before any re-login run check 2 for that account, time `claude auth status` as that account, and read `uptime` and `/proc/pressure/memory`. Re-login only on `WIPED`, `EXPIRED` or `DUE`. On a starved box follow `references/stalled-vm.md` first (its Step F), then run check 2.

1. **Map the environment to its Linux account** with your VM runbook (account, claude.ai login, tile name).
2. **Check the token fields, not the email** (`~/.claude.json` keeps `oauthAccount.emailAddress` after a wipe). Run `scripts/token_status.py` as root for this account and every other account on the box; it prints presence and expiry only (verdicts `OK`, `DUE`, `EXPIRED`, `WIPED`, `UNKNOWN` and exit codes: `--help`):
   ```bash
   vmssh 'mkdir -p -m 700 vm-ops'
   vmcp "${SKILL_DIR}/scripts/token_status.py"
   vmssh "sudo -n python3 -I vm-ops/token_status.py <account> <other accounts>"
   vmssh "sudo -n stat -c 'creds mtime: %y' /home/<account>/.claude/.credentials.json"
   ```
   Use the private `vm-ops` folder and `-I` (Step 4) and stop if the copy fails. Run the `stat` as its own command so the script's exit code stays visible. In a session on the VM run `sudo -n python3 -I "${SKILL_DIR}/scripts/token_status.py" <accounts>` instead (plain `python3` works for the session's own account). `WIPED`: the `mtime` is the wipe time; fix with step 5. `EXPIRED` or `DUE` (within 3 days; `--due-days`): re-login now with step 5.
3. **Find who saw the error first.** List transcripts the account wrote within about 30 s of the wipe (`find /home/<account>/.claude/projects -newermt <wipe-30s> ! -newermt <wipe+15s>`), grep them for `could not be refreshed`, and grep `/home/<account>/.claude/daemon.log` for `auth:` (some accounts have none: read the tile in claude.ai). No transcript near the wipe fits an idle account whose own renewal failed.
4. **Rule out local writers** (a plan-usage poller that only reads the token file: compare its `journalctl --user` run times with the wipe time) and check `last <account>` for unexpected logins.
5. **Fix: re-login by link.** The owner needs no terminal. Use this only to log back in to the SAME account; to change the account follow the runbook's stop, `/login`, start rule. **Do not restart the Remote Control service:** the daemon re-checks the token every 30 s.
   - Record the baseline first: `vmssh 'systemctl show <unit> -p MainPID -p NRestarts'`.
   - Start the login as that account in tmux (the wide pane keeps the URL on one line):
     ```bash
     vmssh 'sudo -n -iu <account> tmux new -d -s relogin -x 400 -y 50 "claude auth login --claudeai --email <account email>; sleep 1800"; sleep 8;
       sudo -n -iu <account> tmux capture-pane -p -J -t relogin'
     ```
   - Give the owner the `https://claude.ai/oauth/authorize?<id>&login_hint=<email>` URL from the pane (older versions printed `https://claude.com/cai/oauth/authorize?...`). They sign in as the account email and pick the org the account used before (a Team org without Claude Code shows "isn't available"). The page shows a one-time code `<code>#<state>`; `<state>` matches the `<id>` in that account's link, so check it to know which pane a pasted code belongs to when several wait.
   - The owner pastes the code into the pane (`sudo -iu <account> tmux attach -t relogin`) or gives it to you in chat; a code given in chat is the owner's go to enter it. Enter it at once and never print or store it elsewhere. It works once, and only for the login process waiting in the pane (it holds the PKCE secret):
     ```bash
     vmssh "sudo -n -iu <account> tmux send-keys -t relogin -l '<code>'; sudo -n -iu <account> tmux send-keys -t relogin Enter"
     ```
     The pane prints `Login successful.`; if the code was rejected or the pane timed out, kill the session and start again (a new pane gives a new URL).
   - Check `sudo -n -iu <account> claude auth status` (`loggedIn: true`, the expected email and org), kill the tmux session, re-run check 2, and re-run `systemctl show`: both must match the baseline. A changed value means the service restarted: report it and check the sessions (Step 4).
   - **Session running as that account:** drop `sudo -n -iu <account>` from every command. **Session on the VM behind a worktree guard:** a single plain command passes, but a compound command (`;`, `&&`, a loop, a chained `sleep`), a long inline `python3 -c`, or a plain `sudo` with an argument that starts with `-` or holds a regex `|` is refused: put those in a script file and run it by its literal path. **Another VM over IAP:** pass a one-shot script as `--command "$(cat file)"`, not on stdin (stdin hung); call `claude` by its full path (a non-login `bash -c` has none on `PATH`); put `timeout 170` on each call.
6. **Resume the casualties.** Sessions that failed mid-turn stop on the error and do not retry; each needs one message. List them read-only with `scripts/scan_casualties.py` run as root, copied to the VM as in check 2:
   ```bash
   vmssh "sudo -n python3 -I vm-ops/scan_casualties.py --since '<start time>' <account>"
   ```
   In a session on the VM run `sudo -n python3 -I "${SKILL_DIR}/scripts/scan_casualties.py"` with the same arguments. Use the wipe time minus 10 minutes as `<start time>` (a session that failed on an earlier rewrite has an older transcript; a time with no offset is UTC) and check the `SUMMARY` line's `since=` before you trust a short list. `STOPPED` (ask shown): give the owner the list; the owner sends each one again; **never message a session yourself to test it**. `RECOVERED`: nothing to do. `PARTIAL` or `UNREADABLE`: run once more, then read that transcript by hand (verdicts and exit codes: `--help`). **Positive control:** if check 3's grep found a transcript with the error that the scan does not list, treat the scan as unproven and read that transcript by hand. Also check anything a poller spawned on that account during the gap.

   **Background pollers should pause on `auth-blocked`, then resume after re-login.** If your task pollers write an `auth-blocked` marker while signed out and wait to avoid losing events, do not re-spawn or seed tasks by hand during the gap; after re-login verify that `auth-blocked` cleared and pollers resumed. A poller can also wake a `STOPPED` session on a new event: read that session before the owner resends the failed message.
7. **Check every other account before you finish.** Run check 2 for all accounts, re-login any `EXPIRED` or `DUE` account now, and record each account's `refresh_expires` in your VM runbook.

Use a narrow `journalctl --since/--until` window: a broad `--since -36h | grep` on a Remote Control unit ran for minutes on a busy box.

## Branch: sign-in due soon (re-login before the wipe)

Use this to check when each account's sign-in will lapse, or to stop a wipe that is coming. Skip the main Steps 1-5.

1. **Read every account's expiry:** check 2 above for all accounts on the box.
2. **Re-login each `EXPIRED` or `DUE` account now** with step 5 above (same account, by link, no restart). It ends with check 2: the account must read `OK` with a new `refresh_expires` about 4 weeks out.
3. **Check again after the old access token's expiry time** (`access_expires` from step 1): the account must read `OK` and `systemctl show` must match the baseline. `WIPED` means a process renewed with the old token: run step 5 once more.
4. **Line the accounts up, only if the owner agrees.** When several accounts fall due within a week of each other, offer to re-login them together so one reminder covers them all; each extra re-login is one more sign-in for the owner.
5. **Record** each account's new `refresh_expires` in your VM runbook and tell the owner the earliest date.
6. **Offer a reminder for the next re-login.** A "next due" line in the runbook reminds nobody. Offer a reminder in one line beside the re-login table and schedule it only when the owner asks (a bare "go" to the table does not set it). Schedule an external reminder or calendar check to fire when the earliest account turns `DUE` (2 to 3 days before its `refresh_expires`), or in 12 hours when that time has passed. Name every account due within a week of it, and this branch. Print the reminder time (or `NO TIMER: <why>` with the earliest date in the owner's local time) and record it in the runbook beside the dates.
