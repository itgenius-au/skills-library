# Architecture

The vault captures Claude Code (and optionally Codex and Antigravity) sessions into BigQuery in two tiers,
plus an optional backup. Everything is per-person and opt-in.

## Data flow

```
Claude Code turn
  UserPromptSubmit -> bq-log-prompt.sh  --\
  Stop             -> bq-log-response.sh --+-> bq insert -> <project>.<dataset>.messages
scheduler (launchd / cron / systemd)
  daily -> vault-flush-offsets.py   (re-run Stop hook for idle lagging sessions: self-heal)
  daily -> sync-transcripts-to-bq.sh -> messages  (+ sync-subagents-to-bq.py, + sync-codex-transcripts-to-bq.py, + sync-antigravity-transcripts-to-bq.py)
  daily -> backup-transcripts-to-gcs.py -> gs://<bucket>/<machine>/<date>.tgz   (optional)
  15s   -> session-heartbeat.sh -> session_heartbeat   (optional)
```

## Why two tiers

The `Stop` hook only writes when a turn ends, so a long multi-tool turn leaves a gap. The
scheduled sync + offset-flush close gaps from missed or failed hook inserts (the offset file
advances only on a successful insert, so a failure is retried, never silently dropped). The
optional 15s heartbeat gives near-real-time liveness for a monitor, separate from the message log.

## Why an isolated service account

Non-interactive jobs (hooks, launchd, cron) must not run as your interactive Google login: an
org "Google Cloud session control" policy makes a lapsed session fail with
`Reauthentication failed. cannot prompt during non-interactive execution`, and the telemetry
stops silently. The fix is a dedicated **least-privilege** service account
(`bigquery.jobUser` + `bigquery.dataEditor`, plus `storage.objectAdmin` on the backup bucket
when backup is on), activated in an **isolated** `CLOUDSDK_CONFIG` so it never touches or churns
your normal `gcloud` login.

## Reliability details

- **bq timeout wrapper** (`lib/bq-timeout.sh`): `bq` has no client-side timeout and can wedge on
  a dead socket; under a non-overlapping scheduler one hung run blocks all later runs. Each `bq`
  call is capped and its whole process subtree is killed on timeout.
- **Portability**: machine name via `scutil` (macOS) or `hostname -s` (Linux); GNU vs BSD `stat`
  and `date` are probed once; hooks use `jq --arg` for injection-safe row building.
- **Cloud SDK on PATH**: hooks and scheduled jobs do not load your shell profile, so setup saves the
  folder of `gcloud` and `bq` as `logging.cloudsdk_bin`, and `_vault.py --shell-env` (and the backup
  job) adds it to the end of PATH. The install self-test runs the hooks with the scheduler's PATH,
  so a `bq` that only your terminal finds fails setup instead of every background job.
- **New service account**: IAM can take a minute or two to see a just-created service account, so
  setup retries the two BigQuery permission calls with backoff (6 tries, about 2 minutes).
- **Dedup / idempotency**: the bulk sync skips sessions already in BigQuery; the subagent and
  Codex syncers dedup by uuid / session id; re-running any script is safe.
- **Backup**: a tarball of `~/.claude/projects` + `~/.codex` to a GCS bucket in your own project;
  retention is a 35-day object-lifecycle rule (no manual pruning); no domain-wide delegation.

## Scheduling per OS

- **macOS**: launchd agents (`com.itgenius.session-vault.*`) - daily sync/flush/backup and the
  15s heartbeat via `StartInterval`.
- **Linux**: cron for the daily jobs; the 15s heartbeat needs a systemd `--user` timer (cron's
  floor is one minute).
- **Windows**: EXPERIMENTAL / unverified (see `windows.md`). The branch installs Task Scheduler jobs
  (via a `.cmd` wrapper - `schtasks` caps `/tr` at 261 chars), pins `CLOUDSDK_PYTHON`, and detaches
  the prompt-hook insert (no heartbeat), but has two known blockers (config-dir gate, hook wiring)
  and is not yet verified on a real Windows box.

## Known limitations

- **Duplicate rows are possible, loss is not.** The design favours at-least-once (never dropping a
  row) over exactly-once. The offset advances only on a successful insert, and a slice `jq` cannot
  parse does not advance it, so rows are retried rather than lost. A single line `jq` cannot read
  is skipped (`lib/skip-bad-lines.py`) and logged to `vault-skipped-lines.log`, so it no longer
  holds up the rest of the session. Two kinds of duplicate exist:
  - **Every prompt is stored twice, by design.** The prompt hook writes a live copy at once (`uuid`
    NULL, the hook's own timestamp); the Stop hook writes the transcript copy at the end of the turn
    (the transcript `uuid` and timestamp). Keeping both means a prompt survives when one writer
    fails, for example a turn that never ends. No column joins the pair exactly: `uuid` is NULL on
    one side and the timestamps differ, so neither `uuid` nor `session_id` + `timestamp` dedups it.
    `uuid IS NOT NULL` keeps only the transcript copies, so it misses a prompt that has only a live
    copy.
  - **Repeats of the same row.** The Stop hook passes `--insert_id=<session>_<previous offset>`
    (0 at first), so row n of a retried group keeps its ID. The prompt hook passes
    `--insert_id=<session>_p_<checksum>` (the first 16 hex characters of a SHA-256 of the final
    row, timestamp included). It uses `shasum` when present, else `sha256sum`, and sends no ID when
    neither exists or the checksum step fails or prints nothing. BigQuery dedupes on it only best-effort, for about a minute, so a retry that comes later (the
    next turn) or two concurrent runs can still write the same row twice. Dedup those by `uuid`
    where it is set. Rows from
    the daily bulk sync carry no `uuid`, and they have no guaranteed lossless dedup key: two
    tool-only rows can share a timestamp and empty text and differ only in `tool_calls`. Compare
    every column before you treat two of them as one.
- **Offline session growth.** The daily bulk sync skips a session whose id is already in the
  vault, so lines appended to a session while the live hooks were NOT running are not re-scanned
  by the bulk pass. The prompt hook seeds a per-session offset and `vault-flush-offsets.py` then
  sweeps any session the hooks touched, which covers the common case; a session that grew with no
  hook activity at all is the residual gap.
- **Modern bash recommended on macOS.** The scripts avoid bash-4-only features and work under the
  stock `/bin/bash` 3.2, but the launchd/systemd units put Homebrew's `bash` first on PATH; a
  modern bash is the tested configuration.

## Not included (v1)

Historical backfill of pre-existing transcripts is deferred to a later version. The setup does
not import history; it captures from install time forward, plus the daily catch-up.
