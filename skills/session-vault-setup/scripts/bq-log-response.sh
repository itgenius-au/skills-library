#!/usr/bin/env bash
# session-vault-setup: BigQuery logger for Claude Code Stop events.
# Reads the JSONL transcript, finds new lines since the last log via a per-session
# offset file, and batch-inserts them to BigQuery in one call. The offset advances
# ONLY on a successful insert, so a failed insert is retried on the next Stop event.
# All targets come from ~/.claude/session-vault-setup.config.json via _vault.py. No-op unless enabled.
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

INPUT=$(cat)
SESSION_ID=$(echo "$INPUT" | jq -r '.session_id // empty')
TRANSCRIPT_PATH=$(echo "$INPUT" | jq -r '.transcript_path // empty')
PROJECT_DIR=$(echo "$INPUT" | jq -r '.cwd // empty')

# Session ids are UUIDs. Validate before using in the offset file path or a BQ row.
case "$SESSION_ID" in
  ""|*[!0-9A-Fa-f-]*) exit 0 ;;
esac

case "${CLAUDE_CODE_ENTRYPOINT:-}" in
    claude-vscode)    CLIENT="vscode" ;;
    claude-cursor)    CLIENT="cursor" ;;
    claude-windsurf)  CLIENT="windsurf" ;;
    claude-jetbrains) CLIENT="jetbrains" ;;
    *)
        if [ -n "${VSCODE_PID:-}" ] || [ "${TERM_PROGRAM:-}" = "vscode" ]; then
            CLIENT="vscode"
        elif [ -n "${CURSOR_CHANNEL:-}" ]; then
            CLIENT="cursor"
        else
            CLIENT="terminal"
        fi
        ;;
esac

# Machine identifier: config override, else scutil (macOS), else hostname -s (Linux).
MACHINE="${VAULT_MACHINE_NAME:-}"
if [ -z "$MACHINE" ] && [ -x /usr/sbin/scutil ]; then
  MACHINE=$(/usr/sbin/scutil --get LocalHostName 2>/dev/null || true)
fi
[ -n "$MACHINE" ] || MACHINE=$(hostname -s)

# Per-session reasoning effort. CLAUDE_EFFORT is set per session and the hook inherits it.
EFFORT="${CLAUDE_EFFORT:-}"

# Skip if no transcript.
[ -z "$TRANSCRIPT_PATH" ] || [ ! -f "$TRANSCRIPT_PATH" ] && exit 0

# Track last-logged line per session.
OFFSET_DIR="${VAULT_OFFSET_DIR:-$HOME/.claude/hooks/.offsets}"
mkdir -p "$OFFSET_DIR"
OFFSET_FILE="${OFFSET_DIR}/${SESSION_ID}"
LAST_LINE=0
[ -f "$OFFSET_FILE" ] && LAST_LINE=$(cat "$OFFSET_FILE")
# The offset feeds an arithmetic context ($((LAST_LINE + 1))); force it to a plain base-10
# integer so a tampered/garbage offset can never inject an expression, and a value like "010"
# is not misread as octal.
case "$LAST_LINE" in ''|*[!0-9]*) LAST_LINE=0 ;; esac
LAST_LINE=$((10#$LAST_LINE))

TOTAL_LINES=$(wc -l < "$TRANSCRIPT_PATH" | tr -d ' ')
[ "$TOTAL_LINES" -le "$LAST_LINE" ] && exit 0

TIMESTAMP=$(date -u +"%Y-%m-%dT%H:%M:%S.000000Z")

# Scheduler PATHs can be deliberately minimal; awk is a standard system tool on every target.
AWK_BIN=$(command -v awk 2>/dev/null || true)
if [ -z "$AWK_BIN" ] && [ -x /usr/bin/awk ]; then
  AWK_BIN=/usr/bin/awk
fi
[ -n "$AWK_BIN" ] || exit 0

# A line jq cannot read (broken JSON, or a bare string, number, array or boolean) is blanked by
# lib/skip-bad-lines.py, so jq reads every other line. Blanking keeps the line numbers, so NR and
# the offset stay right. Only complete lines are read (TOTAL_LINES is wc -l), so a half-written
# last line is never blanked: it is read whole on a later turn. SKIP_REPORT lists the blanked
# lines (number, bytes, reason; never content) and is logged once the offset passes them.
SKIP_DIR=$(mktemp -d -t session-vault-skip.XXXXXX) || exit 0
GROUP_DIR=""
trap 'rm -rf "$SKIP_DIR" ${GROUP_DIR:+"$GROUP_DIR"}' EXIT
SKIP_REPORT="$SKIP_DIR/skipped.txt"
SKIP_LOG="$(dirname "$OFFSET_DIR")/vault-skipped-lines.log"
log_skipped() {  # $1 = the line the offset now covers to
  [ -s "$SKIP_REPORT" ] || return 0
  if [ "${VAULT_DRY_RUN:-0}" = "1" ]; then
    sed 's/^/[dry-run] skipped transcript /' "$SKIP_REPORT"
    return 0
  fi
  # Keep the log small: past 1 MB, keep one older copy.
  if [ -f "$SKIP_LOG" ] && [ "$(wc -c < "$SKIP_LOG" | tr -d ' ')" -ge 1048576 ]; then
    mv -f "$SKIP_LOG" "$SKIP_LOG.1" 2>/dev/null || true
  fi
  # shellcheck disable=SC2016
  "$AWK_BIN" -v cover="$1" -v t="$(date -u +%Y-%m-%dT%H:%M:%SZ)" -v sid="$SESSION_ID" '
    { split($1, a, "="); if (a[2] + 0 <= cover + 0) print "time=" t " session=" sid " " $0 }
  ' "$SKIP_REPORT" >> "$SKIP_LOG" 2>/dev/null || true
}

# Capture jq's exit code: if jq still cannot parse the slice, we must NOT advance the offset (that
# would drop the unparsed rows forever). set +e around the pipeline so pipefail's code reaches jq_rc.
set +e
# The awk and jq programs are single-quoted on purpose: $0, NR and $vars belong to awk and jq.
# shellcheck disable=SC2016
NDJSON=$(head -n "$TOTAL_LINES" "$TRANSCRIPT_PATH" | tail -n +"$((LAST_LINE + 1))" \
  | python3 "$DIR/lib/skip-bad-lines.py" --base "$LAST_LINE" --report "$SKIP_REPORT" \
  | "$AWK_BIN" '$0 ~ /[^ \t\r]/ { printf "{\"_ln\":%d,\"r\":%s}\n", NR, $0 }' \
  | jq -c --arg sid "$SESSION_ID" --arg ts "$TIMESTAMP" --arg pdir "$PROJECT_DIR" --arg client "$CLIENT" --arg machine "$MACHINE" --arg effort "$EFFORT" '
    ._ln as $ln |
    .r |
    # ROW-BUILDER-BEGIN
    (.role // .type // "unknown") as $role |
    (if .message.content then
        (.message.content | if type == "array" then
            [.[] | select(type == "object" and .type == "text") | .text] | join("\n")
        else . end)
    elif .content then
        (if .content | type == "array" then
            [.content[] | select(type == "object" and .type == "text") | .text] | join("\n")
        elif .content | type == "string" then .content
        else "" end)
    else "" end) as $content |
    (if (.message.content | type) == "array" then
        [.message.content[] | select(type == "object" and .type == "tool_use")] | if length > 0 then . else null end
    elif (.content | type) == "array" then
        [.content[] | select(type == "object" and .type == "tool_use")] | if length > 0 then . else null end
    else null end) as $tool_calls |
    (if (.message.content | type) == "array" then
        [.message.content[] | select(type == "object" and .type == "tool_result")]
    elif (.content | type) == "array" then
        [.content[] | select(type == "object" and .type == "tool_result")]
    else [] end) as $tool_results |
    ($content == "" and $tool_calls == null and ($tool_results | length) > 0) as $pure_tool_result |
    # model lives at .message.model in current Claude Code (.model is legacy/empty)
    (.message.model // .model // "") as $model |
    (.gitBranch // "") as $git_branch |
    (.message.usage // {}) as $usage |
    (.message.stop_reason // "") as $stop_reason |
    (.version // "") as $cc_version |
    (.uuid // "") as $uuid |
    (.attributionSkill // "") as $attr_skill |
    # Prefer the per-line transcript timestamp so multiple rows from one batch keep
    # distinct, correctly-ordered times ($ts is a single batch-wide ingestion fallback).
    ((.timestamp // "") | tostring) as $line_ts |
    (if ($line_ts | test("^[0-9]{4}")) then $line_ts else $ts end) as $ts_final |
    select($content != "" or $tool_calls != null or $pure_tool_result) |
    {
        "session_id": $sid,
        "timestamp": $ts_final,
        "uuid": (if $uuid != "" then $uuid else null end),
        "role": (if $pure_tool_result then "tool" else $role end),
        "content": $content,
        "tool_calls": (if $tool_calls then ($tool_calls | tostring) else null end),
        "tool_results": (if $pure_tool_result then ($tool_results | tostring) else null end),
        # per-line cwd follows worktree moves (EnterWorktree); $pdir is the Stop-event launch dir (fallback)
        "project_dir": (.cwd // $pdir),
        "model": (if $model != "" then $model else null end),
        "client": $client,
        "machine": $machine,
        "git_branch": (if $git_branch != "" then $git_branch else null end),
        "input_tokens": ($usage.input_tokens // null),
        "output_tokens": ($usage.output_tokens // null),
        "cache_creation_input_tokens": ($usage.cache_creation_input_tokens // null),
        "cache_read_input_tokens": ($usage.cache_read_input_tokens // null),
        "stop_reason": (if $stop_reason != "" then $stop_reason else null end),
        "cc_version": (if $cc_version != "" then $cc_version else null end),
        "attribution_skill": (if $attr_skill != "" then $attr_skill else null end),
        "effort": (if $effort != "" then $effort else null end)
    } |
    if $pure_tool_result then . + {"event_type": "tool_result"} else . end
    # ROW-BUILDER-END
    | ._ln = $ln
' 2>/dev/null)
jq_rc=$?
set -e

# The filter or jq failed: do NOT advance the offset - retry on the next Stop event so no rows
# are silently lost. (Bad lines are blanked above, so this needs a failure outside the lines.)
if [ "$jq_rc" -ne 0 ]; then
  exit 0
fi

# jq succeeded with zero matching rows: safe to advance (unless dry-run) and stop.
if [ -z "$NDJSON" ]; then
  [ "${VAULT_DRY_RUN:-0}" = "1" ] || echo "$TOTAL_LINES" > "$OFFSET_FILE"
  log_skipped "$TOTAL_LINES"
  exit 0
fi

# Filter and redact before either previewing or inserting. Group mode bounds each bq insert and
# records exactly how far each group covers in the bounded transcript slice.
GROUP_DIR=$(mktemp -d -t session-vault-resp.XXXXXX) || exit 0
if ! printf '%s\n' "$NDJSON" \
  | VAULT_REDACT_SECRETS="${VAULT_REDACT_SECRETS:-1}" \
    python3 "$DIR/lib/rows-filter.py" --group-dir "$GROUP_DIR/g"; then
  exit 0
fi
MANIFEST="$GROUP_DIR/g/groups.tsv"

# A successful filter can still produce no groups. The whole bounded slice is then covered.
if [ ! -s "$MANIFEST" ]; then
  [ "${VAULT_DRY_RUN:-0}" = "1" ] || echo "$TOTAL_LINES" > "$OFFSET_FILE"
  log_skipped "$TOTAL_LINES"
  exit 0
fi

if [ "${VAULT_DRY_RUN:-0}" = "1" ]; then
  echo "[dry-run] batch insert into ${VAULT_BQ_PROJECT}:${VAULT_MESSAGES_TABLE}"
  log_skipped "$TOTAL_LINES"
  while IFS=$'\t' read -r GROUP_INDEX _; do
    GROUP_INDEX=${GROUP_INDEX%$'\r'}
    printf -v GROUP_FILE_NAME 'g%04d.ndjson' "$GROUP_INDEX"
    cat "$GROUP_DIR/g/$GROUP_FILE_NAME"
  done < "$MANIFEST"
  exit 0
fi

# Insert the first group from a FILE (not a pipe): piping through the timeout fallback loses stdin
# under macOS bash 3.2. Later groups are picked up by the next Stop event or the idle flusher.
GROUP_INDEX=""
GROUP_COVER_TO=""
# Manifest columns: index, rows, first line, last line, cover_to; only the first and last are used.
if ! IFS=$'\t' read -r GROUP_INDEX _ _ _ GROUP_COVER_TO < "$MANIFEST"; then
  exit 0
fi
GROUP_INDEX=${GROUP_INDEX%$'\r'}
GROUP_COVER_TO=${GROUP_COVER_TO%$'\r'}
printf -v GROUP_FILE_NAME 'g%04d.ndjson' "$GROUP_INDEX"
GROUP_FILE="$GROUP_DIR/g/$GROUP_FILE_NAME"

export CLOUDSDK_CONFIG="$VAULT_GCLOUD_CONFIG"
# Drop any ambient CLOUDSDK_AUTH_ACCESS_TOKEN: gcloud/bq rank it above the SA in CLOUDSDK_CONFIG,
# and a Claude Code cloud container sets one (an agent-proxy placeholder) that BigQuery rejects.
unset CLOUDSDK_AUTH_ACCESS_TOKEN
# Windows (Git Bash): bq reads the NDJSON file as cp1252 and crashes (UnicodeDecodeError) on any
# non-ASCII character, so nearly every batch fails, the offset never advances and the next batch
# only grows. Force UTF-8 decoding there; macOS/Linux unchanged.
case "${VAULT_OS:-$(uname -s)}" in
  MINGW*|MSYS*|CYGWIN*) export PYTHONUTF8=1 ;;
esac
if run_with_timeout 30 bq insert --ignore_unknown_values \
  --insert_id="${SESSION_ID}_${LAST_LINE}" \
  --project_id="$VAULT_BQ_PROJECT" "$VAULT_MESSAGES_TABLE" "$GROUP_FILE" >/dev/null 2>&1; then
  if [ "$GROUP_COVER_TO" = "END" ]; then
    echo "$TOTAL_LINES" > "$OFFSET_FILE"
    log_skipped "$TOTAL_LINES"
  else
    echo "$((LAST_LINE + GROUP_COVER_TO))" > "$OFFSET_FILE"
    log_skipped "$((LAST_LINE + GROUP_COVER_TO))"
  fi
fi
exit 0
