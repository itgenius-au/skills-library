---
name: session-vault-setup
description: "Set up opt-in Claude Code, Codex, and Antigravity session logging to your own Google BigQuery dataset. Triggers on: set up vault, session logging, memory vault, session vault."
---

> **Config:** all values come from `~/.claude/session-vault-setup.config.json` (override with `SESSION_VAULT_CONFIG`). A template is bundled at [`templates/session-vault-setup.config.example.json`](templates/session-vault-setup.config.example.json). Copy it to `~/.claude/session-vault-setup.config.json`, set `gcp.personal_project` (or `logging.bq_project`) and `logging.enabled: true`, and nothing is hardcoded.

# session-vault-setup - log your Claude sessions to BigQuery

Streams every Claude Code turn (and, optionally, your Codex Desktop and Antigravity sessions) into a
BigQuery dataset in **your own** GCP project (`your-gcp-project`).

**Opt-in and private.** The skill ships inert. Nothing is written until you set
`logging.enabled: true` in your config and run setup. Your data lands only in your own project.

## How it works (two tiers)

- **Live (per turn):** a `UserPromptSubmit` hook logs each prompt; a `Stop` hook logs the
  new transcript lines at the end of every turn. Both are best-effort and never block Claude.
- **Scheduled (daily):** a bulk sync catches anything the hooks missed, an offset-flush sweep
  heals gaps, and subagent, Codex, and Antigravity transcripts are pulled in. Two extras are **off by default**:
  a 15s liveness **heartbeat** and a nightly **GCS backup** of your raw transcripts.

All BigQuery jobs run as a dedicated **least-privilege service account** in an **isolated
gcloud config**, so non-interactive jobs never hit Google's session-control reauth wall and
never disturb your normal `gcloud` login.

## Prerequisites

- Your own GCP project (`your-gcp-project`), and `gcloud` logged in interactively with rights
  to create a service account + IAM in it (plus BigQuery and Secret Manager APIs enabled).
- `gcloud` (with `bq`), `jq`, and `python3` on PATH. Confirm each resolves before you start:
  `command -v gcloud bq jq python3`. On Windows, make sure `python3`/`python` is the real
  interpreter, NOT the Microsoft Store stub, and that `bq` uses it.
- A python3 new enough for gcloud. A stock macOS python3 3.9 is too old. Setup checks this first
  and tells you what to do: install a newer one (`brew install python@3.12`), then run setup with
  `CLOUDSDK_PYTHON` pointing at it. Setup saves that path to your config, so your Claude sessions
  use it too. Do not rely on a `~/.bash_profile` export: Claude Code sessions may not load it.
- macOS (launchd) or Linux (cron; plus systemd for the optional 15s heartbeat).
- **Windows (experimental):** `setup-vault.sh` has a Windows branch (Task Scheduler, `CLOUDSDK_PYTHON`
  pin, detached prompt insert) but it has not been verified end to end on a real Windows box, and
  two gaps remain: setup may abort on the default `gcloud_config_dir` (a Windows `C:\...` path fails
  the path-safety gate), and the hooks need `bash.exe "<script>"` plus a PATH preamble, so they may
  install without logging. On Windows, the step 5 row check matters most.
  See [references/windows.md](references/windows.md).

## Set it up

**Before you start: leave auto mode.** Claude Code's auto mode classifies vault setup as data
exfiltration and blocks it. Press Shift+Tab to switch to manual (default) permission mode, or use
bypass mode, for the setup. Or run the commands below in a terminal yourself.

1. Create `~/.claude/session-vault-setup.config.json` from the bundled template and enable logging:
   ```bash
   cp templates/session-vault-setup.config.example.json ~/.claude/session-vault-setup.config.json
   ```
   Edit `~/.claude/session-vault-setup.config.json` to set `gcp.personal_project` (or `logging.bq_project`),
   `person.email` (`you@example.com`), and `"enabled": true` under `logging`. (Optional: set
   `logging.heartbeat_enabled` / `logging.backup_enabled` in the file.)
2. Preview the plan (no changes, no credentials needed):
   `scripts/setup-vault.sh --dry-run`
3. Apply it (creates the dataset, tables, service account, IAM, isolated config, installs the
   hooks and the OS scheduler; confirm-gated):
   `scripts/setup-vault.sh`
   Setup checks your gcloud login first. If Google asks you to reauthenticate, answer it there.
   A new service account takes a minute or two to become visible to IAM, so setup waits and
   retries the BigQuery permission step (up to 6 tries, about 2 minutes) instead of failing.
   Setup saves the folder of `gcloud` and `bq` as `logging.cloudsdk_bin`, and every vault script
   adds it to its PATH. So the hooks and the daily jobs find the Cloud SDK even when only your
   shell profile (for example `.zshrc` with `~/google-cloud-sdk/bin`) puts it on PATH.
   It ends with a self-test that pushes one row through the prompt hook and one through the Stop
   (reply) hook, the way a Claude session and the daily jobs run them: without your shell's
   `CLOUDSDK_PYTHON`, and with the background jobs' PATH, not your terminal's.
4. Start a new Claude Code session and send ONE prompt.
5. **Confirm it is really logging - do not trust "installed".** The hooks are best-effort and
   silent, so a broken install looks identical to a working one. Query for the rows you just made:
   ```
   CLOUDSDK_CONFIG=<gcloud_config_dir> bq query --nouse_legacy_sql \
     "SELECT role, COUNT(*) AS n FROM \`<project>.claude_memory_vault.messages\`
      WHERE timestamp > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 10 MINUTE)
        AND session_id NOT LIKE '5e1f7e57-%' GROUP BY role"
   ```
   One prompt gives at least one `user` row AND one `assistant` row. **No rows means it is NOT
   working** even though setup "succeeded". **Only `user` rows means the Stop hook is not
   logging.** Either way, go to Troubleshooting. Do not assume it is fine because no error
   appeared; the hooks hide errors by design.

   **Two `user` rows for one prompt is normal.** Two writers store each prompt, so it survives if
   one of them fails: the prompt hook writes a live copy at once (`uuid` empty, the hook's own
   time), and the Stop hook writes the transcript copy at the end of the turn (with the
   transcript's `uuid` and time). No column joins the two copies exactly. `uuid IS NOT NULL`
   selects the transcript copies only, so it misses a prompt that has only a live copy (or only a
   daily-sync copy, which also has no `uuid`).

Re-run `setup-vault.sh` any time (it is idempotent) after flipping a flag, e.g. to turn the
heartbeat or backup on.

## Config keys (in the `logging` block)

| Key | Default | Purpose |
|---|---|---|
| `enabled` | `false` | Master opt-in for the hooks |
| `bq_project` | `gcp.personal_project` | Project holding the vault |
| `bq_dataset` | `claude_memory_vault` | Vault dataset |
| `sa_secret_name` | `local-session-sync-sa-key` | Secret Manager secret holding the SA key |
| `gcloud_config_dir` | `~/.config/gcloud-vault` | Isolated gcloud config |
| `offset_state_dir` | `~/.claude/hooks/.offsets` | Per-session line cursors |
| `heartbeat_enabled` | `false` | 15s liveness heartbeat |
| `backup_enabled` | `false` | Nightly GCS tarball backup |
| `gcs_backup_bucket` | `<project>-claude-vault-backup` | Backup bucket |
| `person.machine_name` | runtime host name | Override the machine tag |
| `redact_secrets` | `true` | Mask high-confidence secrets before upload |
| `antigravity` | `true` | Include Antigravity sessions in the bulk sync. Set `false` to leave them out |
| `exclude_project_globs` | `[]` | Project dirs (globs) the bulk sync never uploads |
| `cloudsdk_python` | (unset) | Python that gcloud/bq run on. Setup sets it on Windows (the SDK's bundled python), and on macOS/Linux when your default python3 is too old and you ran setup with `CLOUDSDK_PYTHON` |
| `cloudsdk_bin` | (set by setup) | Folder(s) holding `gcloud` and `bq`, `:`-separated. Setup saves it on macOS/Linux; every vault script adds it to the end of its PATH. Re-run setup after you move the Cloud SDK |

## Privacy

- **Secret redaction is ON by default for all six writers to the `messages` table:** the prompt
  hook, the Stop hook, and the bulk, subagent, Codex and Antigravity syncers. (The optional
  heartbeat writer inserts metadata only and does not run the redactor.) High-confidence secrets
  (Google/AWS/Stripe/OpenAI-Anthropic/GitHub/Slack keys, PEM private-key blocks, bearer tokens) in
  `content`, `tool_calls` and `tool_results` are masked with `[REDACTED-<kind>]`. Valid JSON in
  `tool_calls` and `tool_results` is decoded and its string values are scanned. A string value that
  holds a complete JSON object or array is decoded for up to three more levels; a JSON-encoded
  scalar string is scanned as text, without another decode. A key after a JSON escape (`\n`, `\"`, `\/`) is
  matched. A private key split across several values of one field is masked from its BEGIN marker
  on. Not covered: other secrets split across values, and JSON object keys. Structural fields (ids,
  timestamps) are untouched. Set `logging.redact_secrets: false` to turn it off.
- **The optional GCS backup is NOT redacted.** It copies the raw transcript files.
- **Main-session tool output is stored.** In the Stop hook and the bulk sync, a transcript record
  that holds only tool results becomes one row with `role = 'tool'` and
  `event_type = 'tool_result'`. `tool_results` holds a JSON list of the blocks, capped at 65,536
  bytes, with image data replaced by its length. The subagent, Codex and Antigravity syncers keep
  their own row shapes and are not capped.
- **Exclude projects** with `logging.exclude_project_globs`. The main-session bulk sync checks the
  transcript's first recorded `cwd`, and falls back to its reconstructed folder and cache key when
  the transcript has no `cwd`. The Antigravity sync checks the first usable workspace path in
  `conversation_summaries.db`. If there is none, it infers a project path from absolute paths in the
  transcript's tool-call arguments (`Path`, `TargetFile`, `DirectoryPath`, `SearchPath` or `Cwd`).
  It skips the check only when neither source gives a project path. Excludes do not
  apply to the prompt and Stop hooks, the subagent and Codex syncers, or the GCS backup.
- **A long backlog lands over several turns.** The Stop hook inserts at most one group per run (at
  most 500 rows, and normally at most 4 MB; a single larger row is sent alone), so after an outage
  a session catches up over its next turns or the daily flush. For each session it flushes, the
  flush reports `flushed` when caught up, `progressing` when the offset moved but a backlog remains,
  and `failed` when the offset did not move.

## Verify and query

- Confirm resolution + preflight (config, plus tools on PATH and gcloud login): `scripts/_vault.py --check`
- Table shapes: see [scripts/schema/messages.schema.json](scripts/schema/messages.schema.json) and [scripts/schema/session_heartbeat.schema.json](scripts/schema/session_heartbeat.schema.json).
- Design and rationale: see [references/architecture.md](references/architecture.md).
- Windows install and its traps: see [references/windows.md](references/windows.md).
- Changing a hook, a syncer or what setup installs: prove nothing is dropped first, with
  [references/changing-the-scripts.md](references/changing-the-scripts.md).

## Uninstall

`scripts/uninstall-vault.sh` removes the hooks, scheduler, installed scripts, and isolated
config. Your logged data stays in BigQuery. Add `--purge-cloud` to also delete the service
account and its key secret (data is still kept).

## Troubleshooting

- **`Reauthentication failed. cannot prompt during non-interactive execution`** - the isolated
  SA is the fix for exactly this. Re-run `setup-vault.sh`; confirm `gcloud_config_dir` holds the
  activated SA (`CLOUDSDK_CONFIG=<dir> gcloud auth list`).
- **`Service account ... does not exist` at the BigQuery IAM step** - a new service account takes a
  minute or two to appear. Setup waits and retries this step (6 tries, about 2 minutes). If it still
  fails, wait a minute and re-run setup: it retries this error on a re-run too.
- **`429 RESOURCE_EXHAUSTED` from `cloudresourcemanager.googleapis.com` at the BigQuery IAM step** -
  Google's per-minute read quota for `getIamPolicy` was hit. The error names the Cloud SDK's shared
  consumer project, not yours, so many people running setup at the same time can hit it. Setup stops
  before it changes anything. Wait a minute and run setup again.
- **Probe query fails right after setup** - IAM can take a minute to propagate. Re-run setup.
- **The self-test says the Stop hook failed, but real sessions log** - check real logging before you
  debug. Compare each recent session's offset file (`~/.claude/hooks/.offsets/<session-id>`) with the
  line count of its transcript, and query that session's `assistant` rows. If they match, the hook
  works: run setup again, and the self-test passes. (A cold-start `bq insert` can occasionally exceed
  the 30-second timeout on a single self-test attempt.)
- **No rows appear** - check `logging.enabled` is true and that `~/.claude/settings.json` has the
  two hooks pointing at `~/.claude/session-vault/`. Hook logs are best-effort and silent by design,
  so to see the REAL error, run the response hook by hand with stderr visible, e.g.
  `bash -x ~/.claude/session-vault/bq-log-response.sh` (or invoke the `bq insert` it runs directly).
  Common hidden causes: a stale/invalid SA key, the wrong `bq_project`, an insert timeout on a slow
  `bq` cold start, or (on Windows) a UTF-8 decode crash and `python`/`bq` resolving to the wrong
  interpreter.
- **Rows log twice / two datasets** - if you already ran a home-grown session logger, its hooks are
  still in `~/.claude/settings.json`. The installer only APPENDS its two hooks (it does not remove
  yours), so every turn logs twice, to both datasets. Read the `--dry-run` hook plan; remove the
  old hooks before or after setup so only the vault's two remain.
- **`invalid_grant: Invalid JWT Signature` on first SA activation** - a freshly minted SA key can
  take a minute to propagate. This is not a bad key. Wait and re-run `setup-vault.sh` (idempotent).
- **Linux 15s heartbeat** - cron cannot fire every 15s. The heartbeat uses a systemd `--user`
  timer; on a host without systemd the heartbeat is unavailable (the rest of the vault still works).
- **Windows: table stays empty, offset file stuck at `0`** - `bq` is resolving the Microsoft Store
  `python` stub. Setup pins `CLOUDSDK_PYTHON` automatically; if it could not detect the SDK's
  bundled python, set `logging.cloudsdk_python` in your config and re-run. The prompt hook already
  detaches its insert on Windows so a slow `bq` cold start does not stall or drop rows. Details in
  [references/windows.md](references/windows.md).
  - `session-vault flush` task always exits 1 on Windows: older installs ran the Stop hook `.sh` directly, which Windows cannot exec (WinError 193). Re-run setup to install `vault-flush-offsets.py`, then run `~/.claude/session-vault/tasks/flush.cmd` once to backfill missed replies with no duplicates.
- **Only `user` rows land, no `assistant` rows** - the prompt hook works but the Stop hook does
  not. Check the session's offset file: `cat ~/.claude/hooks/.offsets/<session-id>`. `0` means the
  Stop hook never logged a turn. Run it by hand with errors visible: send the hook JSON
  `{"session_id":"<session-id>","transcript_path":"<path to the session .jsonl>","cwd":"/tmp"}` on
  stdin to `bash -x ~/.claude/session-vault/bq-log-response.sh`. The daily bulk sync backfills the
  missed replies once the cause is fixed.
- **A session's rows stop at one point, and nothing adds the rest** - the transcript has a line
  that `jq` cannot read: broken JSON, or a JSON string, number, array or boolean (a bare `null`
  passes). Both writers skip such a line with `lib/skip-bad-lines.py` and store every other row:
  - `sync-transcripts-to-bq.sh` prints `Skipped lines: N in M transcript(s)` and one line per
    transcript with the session id and line numbers.
  - The Stop hook (`bq-log-response.sh`) moves its offset past the line and logs it once, with no
    content, to `vault-skipped-lines.log` beside the offset folder (by default
    `~/.claude/hooks/vault-skipped-lines.log`). A half-written last line is never skipped: the hook
    reads only complete lines, and the next turn reads it whole.

  Sessions loaded by an older copy stay short: the old sync kept only the rows before the bad line,
  and later runs skip a session that has any row in BigQuery. The old Stop hook stalled at the line;
  after the update, its next turn or the daily flush resumes from the stored offset. To list the bad
  lines in one transcript (it prints each line number; put the transcript path in place of
  `/path/to/session.jsonl`):

  ```bash
  python3 - /path/to/session.jsonl <<'EOF'
  import json, sys
  for n, line in enumerate(open(sys.argv[1], encoding="utf-8", errors="replace"), 1):
      if not line.strip():
          continue
      try:
          value = json.loads(line)
          ok = value is None or isinstance(value, dict)
      except ValueError:
          ok = False
      if not ok:
          print(n)
  EOF
  ```

  If you copy this from the raw file, remove the two leading spaces from each line, or the
  heredoc never ends. No per-session loader exists yet, so do not load the missing rows by hand: a
  load of the whole transcript duplicates the rows already in the vault. Record the session id and
  the bad line numbers, and leave the transcript and the vault rows as they are.
- **Setup passed but real sessions log nothing (macOS)** - the classic causes live only in your
  terminal: a `CLOUDSDK_PYTHON` export, or a Cloud SDK folder that only your shell profile puts on
  PATH (`gcloud`/`bq` not found by the hooks or the daily jobs). Re-run setup from that terminal: it
  saves both to the config (`logging.cloudsdk_python`, `logging.cloudsdk_bin`), where every vault
  script reads them. Check with `scripts/_vault.py --json`. An install made by an older setup keeps
  its old copied scripts until you re-run setup.
- **`dataset already exists` on the first run** - an older setup failed here after a reauth prompt.
  Setup now refreshes the login first and treats an existing dataset or table as done. Re-run it.
- **Setup blocked as "Data Exfiltration" in Claude Code** - auto mode's classifier refuses to
  provision the vault for you. Switch to manual (default) or bypass mode for the setup, or run
  the commands yourself.
- **Claude Code cloud session: hooks get `Invalid Credentials`** - the cloud container sets
  `CLOUDSDK_AUTH_ACCESS_TOKEN` (an agent-proxy placeholder), and gcloud/bq rank it above the vault SA.
  The vault scripts now drop it before every SA call. Setup's own admin steps still use your login,
  so in a cloud container sign in with `gcloud auth login --no-launch-browser` and run
  `env -u CLOUDSDK_AUTH_ACCESS_TOKEN scripts/setup-vault.sh`. Two limits remain: the container has no
  `crontab`, so setup stops at the scheduler step after the hooks are installed, and the container is
  deleted when idle, so a new cloud session starts with no config and no hooks. Install on your own
  machine for durable logging.
- **IAM-admin missing** - you need rights to create a service account + bindings in your own
  project. Ask whoever owns your GCP project if setup fails at the SA step.
