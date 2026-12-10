# Windows

> **Note:** Make sure the step 5 row check in `SKILL.md` shows real rows after setup.
>
> **Verified end to end on Windows 11** (Git Bash, per-user Cloud SDK under
> `AppData/Local/Google/Cloud SDK`, Claude Code desktop): a re-run of `setup-vault.sh` with no hand
> patches afterwards logs user and assistant rows. Setup now also does what used to be hand fixes
> after every re-run:
> - **PATH and UTF-8 preamble.** Every vault `.sh` (both hooks, the bulk sync, the heartbeat) puts
>   `~/.claude/session-vault/bin` first on PATH and exports `PYTHONUTF8=1` on Windows, because
>   Claude Code and Task Scheduler start them with a bare PATH where `python3` is the Store stub.
>   Setup writes `bin/python3` (a shim for the Python it resolved; an existing working shim is
>   kept) and copies `jq` there when it is missing.
> - **Cloud SDK folder.** Setup saves the folder it finds `gcloud` in as `logging.cloudsdk_bin`
>   (MSYS form) on Windows too, and the `tasks/*.cmd` wrappers use that folder instead of a fixed
>   `Program Files (x86)` path. The wrappers also set `PYTHONUTF8=1`.
> - **Python syncers.** The subagent, Codex and Antigravity syncers call `bq` by its full path
>   (`bq.cmd`, which `subprocess` cannot find from the bare name) and give it `CLOUDSDK_CONFIG` in
>   `C:\...` form, not `/c/...`, which native `bq.cmd` cannot read.
> - **Hooks.** Setup writes only the `"<Git>/bin/bash.exe" "<script>"` form and never adds bare-path
>   duplicates next to it (an existing bare entry is rewritten).
>
> **Still open: the default config dir.** On native Windows python the default `gcloud_config_dir`
> resolves to `C:\Users\<you>\.config\gcloud-vault`, which the path-safety gate rejects, so setup
> stops at once. Set `logging.gcloud_config_dir` to an MSYS-style path with no spaces first, e.g.
> `/c/Users/you/gcv`.
>
> **The setup self-test uses a bare PATH.** On Windows it runs both hooks with `PATH=/usr/bin:/bin`,
> as Claude Code does, so SELF-TEST PASS means the hooks find python3, jq and bq on their own.
> Setup also stops when the copied `jq` does not run under that PATH, or when it cannot save
> `logging.cloudsdk_bin`. The shim points at the base Python, not a virtualenv's.
>
> **A 429 at the IAM step is transient.** The IAM grant step can fail with `429 Too Many Requests`
> right after another change to the project's policy. Wait a minute and re-run setup (idempotent).

`setup-vault.sh` detects the OS, installs the daily jobs with **Task
Scheduler** (not launchd/cron), pins **CLOUDSDK_PYTHON**, and makes the prompt hook's insert
**detached** so a slow `bq` cold start does not stall the prompt or drop the row. Run it the same
way as on macOS/Linux: `scripts/setup-vault.sh --dry-run` then `scripts/setup-vault.sh`.

What is still **manual** is the local toolchain (below): Git Bash, a real Python 3, and `jq.exe`
have to be present before you run setup. The traps that follow are what setup now handles for you,
kept here so you can verify them and diagnose a silent failure - they all fail **silently** because
the hooks swallow errors by design. Everything below was hit on a real install (Windows 11, Git
Bash, PowerShell 5.1, Cloud SDK installed per-user).

## What you need locally

- **Git for Windows** - the hooks run as `"C:/Program Files/Git/bin/bash.exe" "<script>.sh"`.
- **A real Python 3** (python.org installer). Git Bash has no `python3`, and the Windows `python`
  / `python3` on PATH are usually the **Microsoft Store stubs**, which print
  `Python was not found; run without arguments to install from the Microsoft Store` and exit 49.
- **`jq.exe`** on PATH when you run setup. Setup copies it, and writes a **`python3` shim**, into a
  `bin/` next to the installed scripts, which each script puts first on PATH. A hand-made shim is a
  two-line `sh` script:
  ```sh
  #!/bin/sh
  exec "/c/Users/<you>/AppData/Local/Programs/Python/Python313/python.exe" "$@"
  ```
  Also export `USERPROFILE` / `SESSION_VAULT_CONFIG` in it so a stripped scheduler environment still finds
  `~/.claude/session-vault-setup.config.json`.
- Nothing to add to the scripts by hand: each `.sh` puts `bin/` first on PATH, `--shell-env` appends
  the saved Cloud SDK folder and **pins `CLOUDSDK_PYTHON`** (see trap 1).

## Cloud side

Run the same steps `setup-vault.sh` runs (dataset, `messages` table, least-privilege SA with
project `bigquery.jobUser` + dataset-scoped WRITER via `lib/dataset-acl.py`, key into Secret Manager,
`gcloud auth activate-service-account` into the isolated `CLOUDSDK_CONFIG`). From PowerShell call
`gcloud.cmd` / `bq.cmd`. These parts behave identically to macOS/Linux.

## Traps (each one fails silently; setup now handles 1, 2, 4, 5 and 6)

1. **`bq` cannot find Python -> every insert fails, zero rows, no error.** The Cloud SDK's `bq`
   is a bash wrapper; under Git Bash it resolves `python` to the Microsoft Store stub. **Setup now
   pins it:** on Windows it auto-detects the SDK's bundled python and writes
   `logging.cloudsdk_python` into your `~/.claude/session-vault-setup.config.json` (machine-local, non-secret,
   backed up). `_vault.py --shell-env` then exports `CLOUDSDK_PYTHON` for the hooks and the bash
   sync, and the Task Scheduler `.cmd` wrappers set it for the scheduled python jobs. If setup
   cannot find the bundled python it tells you to set `logging.cloudsdk_python` by hand, e.g.
   `/c/Users/<you>/AppData/Local/Google/Cloud SDK/google-cloud-sdk/platform/bundledpython/python.exe`.
   Symptom of a miss: the offset file for a session is created (so the prompt hook ran) but stays
   at `0` and the table is empty.

2. **`bq` cold-starts in ~11s on Windows, and the prompt hook caps it at 10s.** A synchronous
   insert both stalls the prompt ~10s *and* kills the row before it lands. **The prompt hook now
   detects Windows and runs the insert detached** (30s cap), so the prompt returns at once and the
   row arrives a few seconds later; a lost prompt row is backfilled by the daily sync. The **Stop**
   hook stays synchronous (its offset must advance only after a successful insert). macOS/Linux are
   unchanged.

3. **PowerShell 5.1 strips embedded double quotes from native-exe arguments.** This only bites if
   you run `lib/merge-hooks.py` yourself from PowerShell; **setup runs it from Git Bash, so it does
   not hit this.** If you do wire the hooks by hand, run `merge-hooks.py` from **Git Bash** with
   single-quoted args:
   ```sh
   python3 lib/merge-hooks.py --settings "C:/Users/<you>/.claude/settings.json" \
     --prompt-hook '"C:/Program Files/Git/bin/bash.exe" "C:/Users/<you>/.claude/session-vault/bq-log-prompt.sh"' \
     --response-hook '"C:/Program Files/Git/bin/bash.exe" "C:/Users/<you>/.claude/session-vault/bq-log-response.sh"'
   ```
   It prints `updated ...` and writes `settings.json.bak`; **no `.bak` means it never wrote.**

4. **`schtasks /tr` has a 261-character limit.** A task command that sets `CLOUDSDK_CONFIG` and
   calls bash with two quoted paths exceeds it and the task is silently not created. **Setup now
   renders a `.cmd` wrapper per job** (under `~/.claude/session-vault/tasks/`) that sets
   `CLOUDSDK_CONFIG` + `CLOUDSDK_PYTHON` and calls Git Bash, then points `schtasks` at the short
   `.cmd` path. It registers the flush and bulk-sync jobs (plus backup when enabled), staggered.
   Note the tasks are created **"Interactive only"** by default - they run only while you are
   logged in.

5. **The daily flush runs `vault-flush-offsets.py` via `flush.cmd`.** Older installs ran
   `bq-log-response.sh` directly, which Windows cannot exec (`OSError`, WinError 193), so the
   `session-vault flush` task exited 1 and flushed nothing; its timeout path also called
   `os.killpg`, which Windows lacks. It now runs the hook through Git Bash (skipping the WSL and
   Store `bash.exe`). If an install predates the fix, re-run setup, then run
   `~/.claude/session-vault/tasks/flush.cmd` once to backfill.
   **A timed-out hook run stops its whole process tree** (`taskkill /T /F`, with
   `proc.kill()` as the fallback), so a stalled `bq insert` cannot land rows after the timeout.

6. **`settings.json is not valid JSON: 'charmap' codec can't decode byte 0x9d`** at the hooks step.
   Windows python reads files with cp1252 unless told otherwise, and a `settings.json` holding a
   non-cp1252 character (a curly quote, an emoji) fails to load. **Setup now reads and writes
   `settings.json` as UTF-8** and exports `PYTHONUTF8=1`. On an older copy, run setup with
   `PYTHONUTF8=1` set (`PYTHONUTF8=1 bash setup-vault.sh`).

## Running it through Claude Code

Claude Code's **auto mode** classifier blocks the setup commands (and even read-only probes as
the SA) as *Data Exfiltration*, because the vault ships every prompt and response to BigQuery.
That is the classifier working as intended. Either run the commands yourself, or leave auto mode
for the setup session.

## Verify (Windows-specific)

Setup takes several minutes on Windows: each `bq` call cold-starts in about 11 s, so a quiet step
is slow, not stuck. After a re-run, check:

- `grep -l "local fix" ~/.claude/session-vault/*.sh ~/.claude/session-vault/*.py` prints nothing (no
  hand patches left), and `~/.claude/settings.json` has one `bash.exe` vault hook per event.
- BigQuery shows both `user` and `assistant` rows for a session after the re-run. If only `user`
  rows land, run the Stop hook by hand with a bare PATH (as Claude Code does) and read its trace:
  `printf '{"session_id":"<id>","transcript_path":"<jsonl>","cwd":"C:/"}' | env -i HOME="$HOME" PATH=/usr/bin:/bin "C:/Program Files/Git/bin/bash.exe" -x ~/.claude/session-vault/bq-log-response.sh`.
  The session's offset file should then hold the transcript's line count.
- Run each hook the way Claude Code does, with a fake session and `VAULT_DRY_RUN=1`, and check it
  exits 0 with no stderr.
- Reproduce an insert **with errors visible** (the hooks discard them): source the preamble
  exports, `eval "$(python3 _vault.py --shell-env)"`, then run
  `bq insert --project_id=... claude_memory_vault.messages <file>` by hand and time it.
- After a real turn, the session's offset file should hold the transcript's line count, and
  `SELECT session_id, role, COUNT(*) ... GROUP BY 1,2` should show that session.
- `gcloud config list` under the isolated config may print
  `API [cloudresourcemanager.googleapis.com] not enabled` - harmless, the vault does not need it.
- Test rows you insert sit in the streaming buffer and cannot be `DELETE`d for up to ~90 minutes.
