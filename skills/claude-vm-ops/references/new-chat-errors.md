# New chats show errors

Use this when the owner says that chats on the VM, usually new ones, show errors. It stays
read-only. Fixes go through Step 5 of `SKILL.md`.

A Remote Control server can read as healthy while one chat fails to start. The server stays
`active` and writes the failure only to its own journal.

## Steps

1. **Run Steps 1 and 2 of `SKILL.md`.** Look for an account over its `MemoryHigh`. Its program
   files are evicted, so a new chat on that account starts very slowly. Treat this as a
   hypothesis until step 4.
2. **Search every unit for failed chats.** Read `date` on the VM first. Set `<start>` and `<end>`
   as absolute VM-clock times (`YYYY-MM-DD HH:MM:SS`) around the time the owner saw the errors.
   Run this for each `claude-remote-control[-N].service`. It needs root. A `claude-N` account has no root
   (`SKILL.md`, "A `claude-N` session reaches only the accounts `sudo -n -l` lists"): `sudo -n journalctl`
   exits 1 with "a password is required", and a plain `journalctl -u` reads "No entries".
   That is not "no failed chats". Hand the read to an admin session, and report the units as not checked.
   `ps -u <account> -o args=` shows only the live workers' flags, never a chat that already failed.
   ```bash
   timeout 60 sudo -n journalctl -u <unit> --since '<start>' --until '<end>' --no-pager -a -o short-iso -g 'Session faile[d]: Process exited'
   ```
   Keep `-a`: without it the line prints as `[89B blob data]`, because it holds terminal control
   codes. Keep the bracket: a unit's journal also holds the `sudo` audit line of this command,
   and the bracket stops the search from matching its own text. Read the exit code:
   - `0` with lines: each line is one failed session. Note the unit, the time and the `cse_` id.
   - `1` with `-- No entries --`: none found. Step 3 decides whether that means anything.
   - `1` with "a password is required": no root. Report the units as not checked (above).
   - `124`: the search timed out. This proves nothing. Keep any lines it printed, split the
     window into parts and search each part. Report any part that times out again as not checked.
3. **Run a positive control for each unit that found none.** Run the same command on that unit
   with `-g 'Capacit[y]'`, and `--since`/`--until` set to the first minute of the window. It must
   print lines. If it prints nothing, the journal does not cover that window or the unit name is
   wrong: report that unit as not checked, not as clean.
4. **Read around each failure.** The line names no cause, and a lost sign-in writes the same line:
   ```bash
   timeout 60 sudo -n journalctl -u <unit> --since '<one minute before>' --until '<one minute after>' --no-pager -a -o short-iso -g '<cse id>' | grep -v 'COMMAND='
   ```
   The output must hold the `Session failed` line itself. If it does not, this read failed: the
   pipe hides a timeout, so fix the window and run it again, or report the cause as unknown.
   `Failed to refresh session <cse id> token` just before it points to sign-in. With no such line,
   a failure on a throttled account, close to the time the throttling ran, supports memory as the
   cause. It does not prove it, so say "likely" in the report.
5. **Rule out sign-in on every account.** Run `token_status.py` (the sign-in branch of
   `SKILL.md`, check 2).
6. **Compare the count.** Tell the owner how many failed sessions you found against how many
   chats they reported. Name each unit, and each part of the window, that you could not check.
7. **Ask for the error text if the logs do not explain it.** The app can show an error that the
   server never logs. Do not report a cause for chats you could not find.

## What not to use

- **`journalctl -n`.** Each unit redraws its status every second, about 1,160 journal lines per
  minute, so `-n 3000` reaches back only about 2.5 minutes and an older failure reads as clean.
- **External session logs or vaults, for API error text.** Searching stored logs for `API Error`,
  `Request timed out`, and `Overloaded` can return 0 rows because transport errors are often
  shown only in the UI or server journal. That 0-row result is not evidence that no error happened.
- **A row with no transcript in the Step 4 inventory, as proof of a failure.** Its transcript
  fields are absent or `null` until the chat writes a transcript. A chat that the owner has only
  just opened looks the same.
