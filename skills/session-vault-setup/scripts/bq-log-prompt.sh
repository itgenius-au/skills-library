#!/usr/bin/env bash
# session-vault-setup: BigQuery logger for Claude Code UserPromptSubmit events.
# Reads the hook JSON from stdin and logs the user prompt to BigQuery.
# Best-effort: failures never block Claude. All targets come from
# ~/.claude/session-vault-setup.config.json via _vault.py - nothing is hardcoded.
# No-op unless logging.enabled is true.
set -uo pipefail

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

# Resolve config (always succeeds; stays best-effort even if python/_vault is absent).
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
# Current Claude Code sends `.prompt`; older builds used `.user_prompt`. Accept either.
USER_PROMPT=$(echo "$INPUT" | jq -r '.prompt // .user_prompt // empty')
PROJECT_DIR=$(echo "$INPUT" | jq -r '.cwd // empty')
TIMESTAMP=$(date -u +"%Y-%m-%dT%H:%M:%S.000000Z")

# Session ids are UUIDs. Validate before using in a file path or a BQ row: a crafted value
# must never traverse paths or reach an arithmetic/eval context downstream.
case "$SESSION_ID" in
  ""|*[!0-9A-Fa-f-]*) exit 0 ;;
esac

# Seed a per-session offset at 0 the first time we see a session, so the daily offset-flush
# sweep (vault-flush-offsets.py) can heal it even if the Stop hook never runs for this session.
OFFSET_DIR="${VAULT_OFFSET_DIR:-$HOME/.claude/hooks/.offsets}"
mkdir -p "$OFFSET_DIR" 2>/dev/null || true
[ -f "$OFFSET_DIR/$SESSION_ID" ] || printf '0' > "$OFFSET_DIR/$SESSION_ID" 2>/dev/null || true

# Detect client app (CLAUDE_CODE_ENTRYPOINT is the primary signal).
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

# Machine identifier: config override, else scutil (macOS, preserves the case set in
# System Settings), else `hostname -s` (Linux yields the instance name). The absolute
# scutil path matters: it lives in /usr/sbin, which some callers do not carry on PATH,
# and a bare `scutil` would silently fall through and split one machine across identities.
MACHINE="${VAULT_MACHINE_NAME:-}"
if [ -z "$MACHINE" ] && [ -x /usr/sbin/scutil ]; then
  MACHINE=$(/usr/sbin/scutil --get LocalHostName 2>/dev/null || true)
fi
[ -n "$MACHINE" ] || MACHINE=$(hostname -s)

# Skip if no prompt.
[ -z "$USER_PROMPT" ] && exit 0

# Build one NDJSON row with jq --arg for injection-safe escaping.
ROW=$(jq -n -c \
    --arg sid "$SESSION_ID" \
    --arg ts "$TIMESTAMP" \
    --arg content "$USER_PROMPT" \
    --arg pdir "$PROJECT_DIR" \
    --arg client "$CLIENT" \
    --arg machine "$MACHINE" \
    '{session_id: $sid, timestamp: $ts, role: "user", content: $content, tool_calls: null, tool_results: null, project_dir: $pdir, model: "", client: $client, machine: $machine}')

if [ "${VAULT_REDACT_SECRETS:-1}" != "0" ]; then
  ROW=$(printf '%s\n' "$ROW" | python3 "$DIR/lib/redact.py" | jq -c .) || exit 0
else
  ROW=$(printf '%s\n' "$ROW" | jq -c .) || exit 0
fi

CKSUM=""
if command -v shasum >/dev/null 2>&1; then
  CKSUM=$(printf '%s' "$ROW" | shasum -a 256 | cut -c1-16) || CKSUM=""
elif command -v sha256sum >/dev/null 2>&1; then
  CKSUM=$(printf '%s' "$ROW" | sha256sum | cut -c1-16) || CKSUM=""
fi
INSERT_ID_ARG=""
[ -n "$CKSUM" ] && INSERT_ID_ARG="--insert_id=${SESSION_ID}_p_${CKSUM}"

if [ "${VAULT_DRY_RUN:-0}" = "1" ]; then
  echo "[dry-run] insert into ${VAULT_BQ_PROJECT}:${VAULT_MESSAGES_TABLE}"
  echo "$ROW"
  exit 0
fi

# Best-effort insert with a hard cap; failures are swallowed so Claude never blocks.
# Insert from a temp FILE (bq insert's file-arg form), not a pipe: piping through the timeout
# fallback loses stdin under macOS's bash 3.2, silently inserting zero rows.
export CLOUDSDK_CONFIG="$VAULT_GCLOUD_CONFIG"
# Drop any ambient CLOUDSDK_AUTH_ACCESS_TOKEN: gcloud/bq rank it above the SA in CLOUDSDK_CONFIG,
# and a Claude Code cloud container sets one (an agent-proxy placeholder) that BigQuery rejects.
unset CLOUDSDK_AUTH_ACCESS_TOKEN
ROWFILE=$(mktemp -t session-vault-prompt.XXXXXX) || exit 0
printf '%s\n' "$ROW" > "$ROWFILE"
case "${VAULT_OS:-$(uname -s)}" in
  MINGW*|MSYS*|CYGWIN*)
    # Windows (Git Bash): bq cold-starts ~11s, past the 10s cap, so a synchronous insert BOTH
    # stalls the prompt ~10s AND kills the row before it lands. Detach it (30s cap) so the prompt
    # returns at once and the row arrives a few seconds later; a dropped prompt row is backfilled
    # by the daily sync. The Stop hook stays synchronous (its offset must advance only on success).
    # PYTHONUTF8=1: Windows bq reads the row file as cp1252 and crashes (UnicodeDecodeError) on
    # any non-ASCII prompt (arrows, dashes, emoji), dropping the row. Force UTF-8 decoding.
    export PYTHONUTF8=1
    ( run_with_timeout 30 bq insert --ignore_unknown_values ${INSERT_ID_ARG:+"$INSERT_ID_ARG"} --project_id="$VAULT_BQ_PROJECT" "$VAULT_MESSAGES_TABLE" "$ROWFILE" >/dev/null 2>&1
      rm -f "$ROWFILE" ) </dev/null >/dev/null 2>&1 &
    disown 2>/dev/null || true
    ;;
  *)
    # macOS / Linux: unchanged - synchronous with the 10s cap.
    run_with_timeout 10 bq insert --ignore_unknown_values ${INSERT_ID_ARG:+"$INSERT_ID_ARG"} --project_id="$VAULT_BQ_PROJECT" "$VAULT_MESSAGES_TABLE" "$ROWFILE" >/dev/null 2>&1 || true
    rm -f "$ROWFILE"
    ;;
esac
