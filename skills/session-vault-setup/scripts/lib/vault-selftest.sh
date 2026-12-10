#!/usr/bin/env bash
# session-vault-setup install self-test. Push ONE prompt row through the REAL prompt hook and ONE
# reply row through the REAL Stop (response) hook, and confirm each lands in BigQuery. A config
# that parses and a green read-probe do NOT prove the write path works: the hooks swallow errors
# by design, so a broken install looks identical to a working one until you query for a row you
# just made. This closes that gap at setup time.
#
# The hooks run WITHOUT the setup shell's CLOUDSDK_PYTHON. A Claude Code session does not inherit
# an export from the terminal you ran setup in; the hooks get it only from the config pin
# (logging.cloudsdk_python, emitted by _vault.py --shell-env). Testing with the setup shell's value
# would pass here and then log nothing in real sessions.
#
# The hooks also run with the background jobs' PATH when the caller sets VAULT_SELFTEST_PATH
# (setup-vault.sh passes the scheduler PATH it renders), not with the setup shell's PATH. A bq that
# only the setup terminal can find (issue #957: ~/google-cloud-sdk/bin added by .zshrc) then fails
# here instead of in every background job. Only the two hook calls use it; the self-test's own tools
# keep the caller's PATH. Unset: the hooks keep the caller's PATH.
#
# Sourced by setup-vault.sh, which calls `vault_self_test <prompt-hook> [<response-hook>]` after
# install. The caller has already exported VAULT_BQ_PROJECT, VAULT_MESSAGES_TABLE and
# VAULT_GCLOUD_CONFIG. Retry count and sleep are overridable (VAULT_SELFTEST_RETRIES /
# VAULT_SELFTEST_SLEEP) so the tests can run it against a mock bq with no waiting.
#
# shellcheck disable=SC2154  # VAULT_* come from the caller's environment (setup-vault.sh).

vault_self_test() {
  local prompt_hook="$1" response_hook="${2:-}"
  local retries="${VAULT_SELFTEST_RETRIES:-8}"
  local sleep_s="${VAULT_SELFTEST_SLEEP:-4}"
  # A random per-run UUID token (not PID+second, which can collide across concurrent setups and
  # false-PASS on another run's row). Confirmed by EXACT content equality, never a substring LIKE.
  local token
  token="$(python3 -c 'import uuid; print(uuid.uuid4().hex)' 2>/dev/null)"
  [ -n "$token" ] || token="$(date -u +%Y%m%d%H%M%S)$$${RANDOM}${RANDOM}"
  # Per-run session id with a fixed "5e1f7e57-" prefix (hex-only, so it passes the hooks'
  # session_id validation; queries exclude it with NOT LIKE '5e1f7e57-%'). Unique per run, so an
  # interrupted run's leftover offset can never make the Stop hook skip the next run's transcript.
  local tail12
  tail12="$(printf '%s' "$token" | tr -dc '0-9a-f' | cut -c1-12)"
  [ "${#tail12}" -eq 12 ] || tail12="$(printf '%012d' "$((RANDOM * RANDOM))" | cut -c1-12)"
  local sentinel="5e1f7e57-0000-4000-8000-${tail12}"
  local content="session-vault install self-test $token"
  local reply="session-vault install self-test reply $token"
  local hook_path="${VAULT_SELFTEST_PATH:-$PATH}"

  if [ ! -f "$prompt_hook" ]; then
    printf 'SELF-TEST FAILED: prompt hook not found at %s\n' "$prompt_hook" >&2
    return 1
  fi
  if [ -n "$response_hook" ] && [ ! -f "$response_hook" ]; then
    printf 'SELF-TEST FAILED: Stop (response) hook not found at %s\n' "$response_hook" >&2
    return 1
  fi

  # Drive the REAL prompt hook exactly as Claude Code does: hook JSON on stdin, real insert. Build
  # the payload with jq --arg so an install path (cwd) with a quote or backslash cannot break the
  # JSON and false-FAIL a healthy install.
  local payload
  payload="$(jq -n -c --arg sid "$sentinel" --arg prompt "$content" --arg cwd "${INSTALL_DIR:-/tmp}" \
    '{session_id: $sid, prompt: $prompt, cwd: $cwd}')" || {
      printf 'SELF-TEST FAILED: could not build the test payload (jq missing?).\n' >&2
      return 1
    }
  printf '%s' "$payload" | env -u CLOUDSDK_PYTHON PATH="$hook_path" VAULT_DRY_RUN=0 bash "$prompt_hook" >/dev/null 2>&1 || true

  # Drive the REAL Stop hook with a one-line transcript holding an assistant reply, the way Claude
  # Code calls it at the end of a turn. The prompt hook above seeded this session's offset at 0.
  local transcript=""
  if [ -n "$response_hook" ]; then
    transcript="$(mktemp -t session-vault-selftest.XXXXXX)" || {
      printf 'SELF-TEST FAILED: could not create a temp transcript.\n' >&2
      return 1
    }
    jq -n -c --arg text "$reply" --arg ts "$(date -u +%Y-%m-%dT%H:%M:%S.000Z)" \
      '{type: "assistant", timestamp: $ts, message: {role: "assistant", content: [{type: "text", text: $text}]}}' \
      > "$transcript"
    jq -n -c --arg sid "$sentinel" --arg tp "$transcript" --arg cwd "${INSTALL_DIR:-/tmp}" \
      '{session_id: $sid, transcript_path: $tp, cwd: $cwd}' \
      | env -u CLOUDSDK_PYTHON PATH="$hook_path" VAULT_DRY_RUN=0 bash "$response_hook" >/dev/null 2>&1 || true
  fi

  # Streaming inserts take a few seconds to become queryable; poll before giving up. Exact content
  # equality (the token is a unique UUID with no quotes) so no other run's row can be mistaken.
  local got_prompt=0 got_reply=0 i
  [ -n "$response_hook" ] || got_reply=1
  for (( i=1; i<=retries; i++ )); do
    [ "$got_prompt" = 1 ] || { _vault_selftest_landed "$sentinel" "$content" && got_prompt=1; }
    [ "$got_reply" = 1 ]  || { _vault_selftest_landed "$sentinel" "$reply" && got_reply=1; }
    if [ "$got_prompt" = 1 ] && [ "$got_reply" = 1 ]; then break; fi
    if [ "$i" -lt "$retries" ]; then sleep "$sleep_s"; fi
  done

  [ -n "$transcript" ] && rm -f "$transcript"
  _vault_selftest_cleanup "$sentinel"
  if [ "$got_prompt" = 1 ] && [ "$got_reply" = 1 ]; then
    printf 'SELF-TEST PASS: rows written through the %s landed in %s.\n' \
      "$([ -n "$response_hook" ] && echo 'prompt hook and the Stop hook' || echo 'prompt hook')" \
      "$VAULT_MESSAGES_TABLE"
    return 0
  fi

  [ "$got_prompt" = 1 ] || printf 'SELF-TEST FAILED: a row pushed through the prompt hook did NOT land in %s after %s tries.\n' \
    "$VAULT_MESSAGES_TABLE" "$retries" >&2
  [ "$got_reply" = 1 ] || printf 'SELF-TEST FAILED: a reply pushed through the Stop hook did NOT land in %s after %s tries.\n' \
    "$VAULT_MESSAGES_TABLE" "$retries" >&2
  printf '  The install looks done but is NOT logging. The hooks ran without this shell'"'"'s CLOUDSDK_PYTHON,\n' >&2
  printf '  as a Claude Code session would.\n' >&2
  if [ -n "${VAULT_SELFTEST_PATH:-}" ]; then
    printf '  They also ran with the background jobs'"'"' PATH, not this shell'"'"'s:\n    %s\n' "$hook_path" >&2
    printf '  If bq, jq or python3 is not on that PATH, the hooks and the daily jobs cannot run it.\n' >&2
    printf '  Re-run setup from a shell where "command -v gcloud bq" finds both: it saves their folder as\n' >&2
    printf '  logging.cloudsdk_bin, which every vault script adds to its PATH.\n' >&2
  fi
  printf '  Run the prompt hook by hand with errors visible:\n' >&2
  printf '    printf %s | env -u CLOUDSDK_PYTHON PATH=%s bash -x %s\n' \
    "'{\"session_id\":\"5e1f7e57-0000-4000-8000-000000000001\",\"prompt\":\"probe\",\"cwd\":\"/tmp\"}'" \
    "'$hook_path'" "$prompt_hook" >&2
  return 1
}

# Exit 0 if a row with this exact content landed for the sentinel session.
_vault_selftest_landed() {
  local sentinel="$1" text="$2" found
  found=$(env -u CLOUDSDK_AUTH_ACCESS_TOKEN CLOUDSDK_CONFIG="$VAULT_GCLOUD_CONFIG" bq --project_id="$VAULT_BQ_PROJECT" \
            query --nouse_legacy_sql --format=csv \
            "SELECT COUNT(*) FROM \`${VAULT_BQ_PROJECT}.${VAULT_MESSAGES_TABLE}\` WHERE session_id='${sentinel}' AND content = '${text}'" \
            2>/dev/null | tail -n 1)
  case "$found" in
    ''|*[!0-9]*) return 1 ;;                 # header / blank / non-numeric: not yet
    *) [ "$found" -ge 1 ] ;;
  esac
}

# Remove the stray offset file the hooks seed for the sentinel session (best-effort).
_vault_selftest_cleanup() {
  local sentinel="$1"
  local offset_dir="${VAULT_OFFSET_DIR:-$HOME/.claude/hooks/.offsets}"
  rm -f "${offset_dir:?}/${sentinel}" 2>/dev/null || true
}
