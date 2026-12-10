#!/usr/bin/env bash
# session-vault-setup: bulk-sync local Claude Code JSONL transcripts to BigQuery.
# Finds main-session transcripts not yet in BQ, parses them into NDJSON, and batch-loads via
# bq load, then fans out to the subagent and Codex python syncers. Safe to re-run (idempotent):
# sessions already in BQ are skipped. All targets come from ~/.claude/session-vault-setup.config.json via
# _vault.py - nothing is hardcoded. No-op unless enabled.
#
# Usage: ./sync-transcripts-to-bq.sh [--dry-run]   (or set VAULT_DRY_RUN=1)
#
# Run before machine moves, periodically, or whenever you want a full vault backup.
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

# Windows: Claude Code and Task Scheduler start this script with a bare PATH, where `python3` is
# the Microsoft Store placeholder. Put the vault's own bin/ (python3 shim, jq.exe) first, and make
# Python read files as UTF-8 (cp1252 otherwise). The Cloud SDK folder comes from
# logging.cloudsdk_bin via --shell-env below. No-op on macOS and Linux.
case "${VAULT_OS:-$(uname -s 2>/dev/null)}" in
  MINGW*|MSYS*|CYGWIN*)
    if [ -d "$DIR/bin" ]; then PATH="$DIR/bin:$PATH"; fi
    export PATH PYTHONUTF8=1 ;;
esac

VAULT_ENV="$(python3 "$DIR/_vault.py" --shell-env 2>/dev/null || true)"
eval "$VAULT_ENV"
[ "${VAULT_ENABLED:-0}" = "1" ] || exit 0
[ -n "${VAULT_BQ_PROJECT:-}" ] || exit 0

# shellcheck disable=SC1091
. "$DIR/lib/bq-timeout.sh" 2>/dev/null || true
if ! command -v run_with_timeout >/dev/null 2>&1; then
  run_with_timeout() { shift; "$@"; }  # no cap available - run directly
fi

# Authenticate as the isolated least-privilege vault gcloud config (see setup). Exporting it here
# means a manual run and the scheduled unit hit the same credentials.
export CLOUDSDK_CONFIG="$VAULT_GCLOUD_CONFIG"
# Drop any ambient CLOUDSDK_AUTH_ACCESS_TOKEN: gcloud/bq rank it above the SA in CLOUDSDK_CONFIG,
# and a Claude Code cloud container sets one (an agent-proxy placeholder) that BigQuery rejects.
unset CLOUDSDK_AUTH_ACCESS_TOKEN

# bq needs an explicit project. gcloud's default project is often unset (notably on a fresh
# machine right after a move), and the bq calls below without --project_id would die with
# "Cannot start a job without a project id". Export the resolved project so every bq invocation
# inherits it. (See memory: "bq cp Needs --project_id".)
export CLOUDSDK_CORE_PROJECT="${CLOUDSDK_CORE_PROJECT:-$VAULT_BQ_PROJECT}"

CLAUDE_PROJECTS="$HOME/.claude/projects"

# Machine identifier: config override, else scutil (macOS), else hostname -s (Linux).
# Absolute /usr/sbin/scutil: a scheduler (launchd/systemd) may not put /usr/sbin on PATH, so a
# bare `scutil` silently falls through to `hostname -s` - which would stamp rows into the SAME
# messages table under a second hostname for the same box.
MACHINE="${VAULT_MACHINE_NAME:-}"
if [ -z "$MACHINE" ] && [ -x /usr/sbin/scutil ]; then
  MACHINE=$(/usr/sbin/scutil --get LocalHostName 2>/dev/null || true)
fi
[ -n "$MACHINE" ] || MACHINE=$(hostname -s)

DRY_RUN=false
[[ "${1:-}" == "--dry-run" ]] && DRY_RUN=true
[ "${VAULT_DRY_RUN:-0}" = "1" ] && DRY_RUN=true

RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[0;33m'
NC='\033[0m'

ok()   { echo -e "  ${GREEN}+${NC} $1"; }
skip() { echo -e "  ${YELLOW}-${NC} $1"; }
fail() { echo -e "  ${RED}x${NC} $1"; }

FQ_TABLE="${VAULT_BQ_PROJECT}.${VAULT_MESSAGES_TABLE}"

if [[ "$DRY_RUN" == true ]]; then
  echo -e "${YELLOW}DRY RUN${NC} - resolved target: ${VAULT_BQ_PROJECT}:${VAULT_MESSAGES_TABLE} (no bq/gcs writes)"
fi

# ─────────────────────────────────────────────
# 1. Get sessions already in BQ
# ─────────────────────────────────────────────
echo "=== Fetching existing BQ sessions ==="

# 300s cap: a wedged query (no bq client timeout) would otherwise hang this daily job forever
# under its non-overlapping scheduler. On timeout run_with_timeout returns 124, pipefail
# propagates it, and set -e aborts the run cleanly - the next day's run retries.
BQ_SESSIONS=$(run_with_timeout 300 bq query --nouse_legacy_sql --format=csv --max_rows=10000 \
  "SELECT DISTINCT session_id FROM \`${FQ_TABLE}\`" \
  | tail -n +2)  # skip header

BQ_COUNT=$(echo "$BQ_SESSIONS" | grep -c . || true)
echo "  Found $BQ_COUNT sessions already in BQ"

# ─────────────────────────────────────────────
# 2. Find local JSONL files not yet in BQ
# ─────────────────────────────────────────────
echo ""
echo "=== Scanning local transcripts ==="

TMPDIR=$(mktemp -d)
trap 'rm -rf "$TMPDIR"' EXIT

# Build the lookup set as a sorted file (portable: macOS /bin/bash is 3.2 and has no associative
# arrays). Membership is tested with `grep -qxF` below.
EXISTING_FILE="$TMPDIR/existing_sessions.txt"
printf '%s\n' "$BQ_SESSIONS" | grep -v '^$' | sort -u > "$EXISTING_FILE" || true

NEW_COUNT=0
SKIP_COUNT=0
TOTAL_COUNT=0
EXCLUDED_COUNT=0
SKIPPED_LINES=0    # transcript lines jq cannot read, blanked by lib/skip-bad-lines.py
SKIPPED_FILES=0
: > "$TMPDIR/skipped-lines.txt"

# Privacy: only pay the per-file exclude check when the user has configured exclude globs. If the
# config cannot be read, fail CLOSED (enforce the per-file check) rather than upload silently.
EXCLUDE_ACTIVE=false
GLOBS_N="$(python3 "$DIR/_vault.py" --json 2>/dev/null | jq -r '.exclude_project_globs | length' 2>/dev/null || true)"
if ! printf '%s' "$GLOBS_N" | grep -qE '^[0-9]+$'; then
  echo "  WARN: could not read exclude config - enforcing the per-file check (fail-closed)"
  EXCLUDE_ACTIVE=true
elif [ "$GLOBS_N" -gt 0 ]; then
  EXCLUDE_ACTIVE=true
fi

# Find all main session JSONL files (skip subagent transcripts)
while IFS= read -r jsonl_file; do
  TOTAL_COUNT=$((TOTAL_COUNT + 1))

  # Extract session ID from filename (UUID.jsonl)
  filename=$(basename "$jsonl_file" .jsonl)

  # Skip non-UUID filenames
  if ! [[ "$filename" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]]; then
    continue
  fi

  # Skip if already in BQ
  if grep -qxF "$filename" "$EXISTING_FILE"; then
    SKIP_COUNT=$((SKIP_COUNT + 1))
    continue
  fi

  # Derive project dir from path
  # Path: ~/.claude/projects/{cache-key}/{session-id}.jsonl
  project_cache_key=$(basename "$(dirname "$jsonl_file")")
  # Convert cache key back to path: -Users-foo-bar -> /Users/you/bar
  project_dir="${project_cache_key//-//}"

  # Blank every line jq cannot read (broken JSON, or a bare string, number, array or boolean):
  # one such line would stop jq there and lose every later record. Every read below uses this
  # clean copy, so a bad line can no longer hide the cwd from the exclude check either.
  # The whole file: a complete last record with no newline still loads, and a half-written one
  # is reported as reason=partial-last-line.
  clean_file="$TMPDIR/clean.jsonl"
  if ! python3 "$DIR/lib/skip-bad-lines.py" --report "$TMPDIR/one-skip.txt" \
      < "$jsonl_file" > "$clean_file" 2>/dev/null; then
    fail "could not read $jsonl_file - skipping it this run"
    continue
  fi

  # Privacy: skip whole projects the user excluded (never upload their transcripts). Match the glob
  # against the transcript's REAL path (its own `cwd` field - authoritative, since the cache-key
  # "-" -> "/" reconstruction cannot recover a hyphen in the path), falling back to the reconstructed
  # dir and the on-disk cache key. On a check error, fail CLOSED (skip rather than risk uploading).
  if [ "$EXCLUDE_ACTIVE" = true ]; then
    real_cwd="$(jq -r 'select(.cwd) | .cwd' "$clean_file" 2>/dev/null | head -n 1 || true)"
    ex_rc=0
    if [ -n "$real_cwd" ]; then
      # cwd is authoritative - match ONLY it, so the lossy reconstruction cannot falsely exclude.
      python3 "$DIR/_vault.py" --excluded "$real_cwd" >/dev/null 2>&1 || ex_rc=$?
    elif [ -s "$TMPDIR/one-skip.txt" ]; then
      # No readable cwd, and a line was skipped: the skipped line may have held it, and the
      # reconstruction cannot recover a hyphen in the path. Fail closed.
      skip "no readable cwd in $filename after skipping a broken line - not uploaded (exclude check)"
      EXCLUDED_COUNT=$((EXCLUDED_COUNT + 1)); continue
    else
      # No cwd in the transcript: fall back to the reconstructed dir + on-disk cache key.
      python3 "$DIR/_vault.py" --excluded "$project_dir" "$project_cache_key" >/dev/null 2>&1 || ex_rc=$?
    fi
    if [ "$ex_rc" -eq 0 ]; then
      EXCLUDED_COUNT=$((EXCLUDED_COUNT + 1)); continue
    elif [ "$ex_rc" -ge 2 ]; then
      skip "exclude check errored for $project_dir - skipping to be safe"
      EXCLUDED_COUNT=$((EXCLUDED_COUNT + 1)); continue
    fi
  fi

  # Parse JSONL into BQ-compatible NDJSON. The parser lives in lib/parse-transcript.jq so the
  # tests can run it over fixtures without bq or a config. Untimed lines (file-history
  # snapshots) inherit the nearest earlier timestamp in the file; a leading untimed line gets
  # the file's first timestamp, found here in a cheap first pass. See the .jq header for why.
  first_ts=$(jq -r 'select((.timestamp // "") | type == "string" and test("^[0-9]{4}")) | .timestamp' \
    "$clean_file" 2>/dev/null | head -n 1 || true)
  # Append this file's rows only when jq read all of it: a part-loaded session is never read
  # again (later runs skip any session with a row in BigQuery). A failed file loads nothing and
  # is retried next run.
  if ! jq -c -n --arg sid "$filename" --arg pdir "$project_dir" --arg machine "$MACHINE" \
    --arg first_ts "${first_ts:-}" -f "$DIR/lib/parse-transcript.jq" \
    "$clean_file" > "$TMPDIR/one.ndjson" 2>/dev/null; then
    fail "jq could not read $filename - not loaded, retried next run"
    continue
  fi
  cat "$TMPDIR/one.ndjson" >> "$TMPDIR/batch.ndjson"

  if [ -s "$TMPDIR/one-skip.txt" ]; then
    n=$(wc -l < "$TMPDIR/one-skip.txt" | tr -d ' ')
    SKIPPED_LINES=$((SKIPPED_LINES + n))
    SKIPPED_FILES=$((SKIPPED_FILES + 1))
    printf '    %s: lines %s\n' "$filename" \
      "$(sed 's/^line=\([0-9]*\).*/\1/' "$TMPDIR/one-skip.txt" | paste -sd, -)" >> "$TMPDIR/skipped-lines.txt"
  fi

  NEW_COUNT=$((NEW_COUNT + 1))

done < <(find "$CLAUDE_PROJECTS" -maxdepth 2 -name "*.jsonl" -not -path "*/subagents/*" 2>/dev/null)

echo "  Total local: $TOTAL_COUNT | Already in BQ: $SKIP_COUNT | Excluded: $EXCLUDED_COUNT | New: $NEW_COUNT"
echo "  Skipped lines: $SKIPPED_LINES in $SKIPPED_FILES transcript(s) (lines jq cannot read; every other row loads)"
cat "$TMPDIR/skipped-lines.txt"

# Privacy: filter every row before upload so tool results are bounded. Secret redaction is default
# ON and skipped only when VAULT_REDACT_SECRETS is 0. A hard failure here must abort.
if [ -s "$TMPDIR/batch.ndjson" ]; then
  if [ "${VAULT_REDACT_SECRETS:-1}" = "1" ]; then
    echo "  Redacting secrets before upload"
  fi
  if VAULT_REDACT_SECRETS="${VAULT_REDACT_SECRETS:-1}" \
    python3 "$DIR/lib/rows-filter.py" < "$TMPDIR/batch.ndjson" > "$TMPDIR/batch.filtered.ndjson"; then
    mv "$TMPDIR/batch.filtered.ndjson" "$TMPDIR/batch.ndjson"
  else
    fail "row filtering failed - NOT uploading unfiltered content"
    exit 1
  fi
fi

# ─────────────────────────────────────────────
# 3. Upload to BQ
# ─────────────────────────────────────────────
echo ""

if [[ $NEW_COUNT -eq 0 ]]; then
  echo -e "${GREEN}All main sessions already in BQ.${NC}"
else
  ROW_COUNT=$(wc -l < "$TMPDIR/batch.ndjson" | tr -d ' ')
  FILE_SIZE=$(du -h "$TMPDIR/batch.ndjson" | cut -f1)
  echo "=== Uploading $ROW_COUNT rows ($FILE_SIZE) from $NEW_COUNT sessions ==="

  if [[ "$DRY_RUN" == true ]]; then
    echo -e "${YELLOW}DRY RUN - skipping upload${NC}"
    echo "  Would load: $TMPDIR/batch.ndjson"
    echo "  Into:       ${VAULT_BQ_PROJECT}:${VAULT_MESSAGES_TABLE}"
  elif run_with_timeout 300 bq load --source_format=NEWLINE_DELIMITED_JSON \
    --max_bad_records=100 \
    --ignore_unknown_values \
    --project_id="$VAULT_BQ_PROJECT" \
    "$VAULT_MESSAGES_TABLE" \
    "$TMPDIR/batch.ndjson"; then
    echo -e "${GREEN}Done!${NC} Uploaded $ROW_COUNT rows from $NEW_COUNT new sessions."
  else
    fail "bq load failed"
    echo "  Batch file preserved at: $TMPDIR/batch.ndjson"
    trap '' EXIT  # don't clean up on failure
    exit 1
  fi
fi

# ─────────────────────────────────────────────
# 4. Subagent (sidechain) sync
# ─────────────────────────────────────────────
# Real-time hooks never capture subagent transcripts, and the main sync above
# explicitly skips them. Run the dedicated Python helper for sidechain content.
echo ""
echo "=== Subagent (sidechain) sync ==="
if [[ -x "$DIR/sync-subagents-to-bq.py" ]]; then
  # Explicit branches, not "${ARR[@]}" - an empty indexed array under `set -u` is an "unbound
  # variable" error on macOS bash 3.2. 1800s cap: these helpers make their own bq calls.
  if [[ "$DRY_RUN" == true ]]; then
    run_with_timeout 1800 "$DIR/sync-subagents-to-bq.py" --dry-run || fail "subagent sync failed"
  else
    run_with_timeout 1800 "$DIR/sync-subagents-to-bq.py" || fail "subagent sync failed"
  fi
else
  skip "sync-subagents-to-bq.py not found or not executable - skipping sidechain sync"
fi

# ─────────────────────────────────────────────
# 5. Codex sync
# ─────────────────────────────────────────────
# Codex stores transcripts under ~/.codex/sessions and ~/.codex/archived_sessions, not
# ~/.claude/projects, so neither Claude Code hooks nor the main Claude JSONL scan can see them.
echo ""
echo "=== Codex sync ==="
if [[ -x "$DIR/sync-codex-transcripts-to-bq.py" ]]; then
  if [[ "$DRY_RUN" == true ]]; then
    run_with_timeout 1800 "$DIR/sync-codex-transcripts-to-bq.py" --dry-run || fail "Codex sync failed"
  else
    run_with_timeout 1800 "$DIR/sync-codex-transcripts-to-bq.py" || fail "Codex sync failed"
  fi
else
  skip "sync-codex-transcripts-to-bq.py not found or not executable - skipping Codex sync"
fi

# ─────────────────────────────────────────────
# 6. Antigravity sync
# ─────────────────────────────────────────────
# Antigravity stores transcripts under ~/.gemini/antigravity/brain/<id>/.system_generated/logs/transcript.jsonl.
echo ""
echo "=== Antigravity sync ==="
# A failure here is non-fatal like the Codex section above: it is the last section, and
# `|| fail` keeps the run going, so the Claude, subagent and Codex syncs are never aborted
# or masked. Opt out with logging.antigravity = false.
if [ "${VAULT_ANTIGRAVITY:-1}" = "0" ]; then
  skip "Antigravity sync disabled (logging.antigravity = false)"
elif [[ -x "$DIR/sync-antigravity-transcripts-to-bq.py" ]]; then
  if [[ "$DRY_RUN" == true ]]; then
    run_with_timeout 1800 "$DIR/sync-antigravity-transcripts-to-bq.py" --dry-run || fail "Antigravity sync failed"
  else
    run_with_timeout 1800 "$DIR/sync-antigravity-transcripts-to-bq.py" || fail "Antigravity sync failed"
  fi
else
  skip "sync-antigravity-transcripts-to-bq.py not found or not executable - skipping Antigravity sync"
fi
