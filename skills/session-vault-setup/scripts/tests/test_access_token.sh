#!/usr/bin/env bash
# The vault must write as its own SA, never as an ambient CLOUDSDK_AUTH_ACCESS_TOKEN. gcloud and
# bq rank that variable above every credential in CLOUDSDK_CONFIG, and a Claude Code cloud
# container sets it (an agent-proxy placeholder), so without the unset every insert failed with
# "Invalid Credentials". A stub bq records whether the token reached it.
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SV="$(cd "$DIR/.." && pwd)"
fail=0

SCRATCH="$(mktemp -d)"
trap 'rm -rf "$SCRATCH"' EXIT

mkdir -p "$SCRATCH/bin"
cat > "$SCRATCH/bin/bq" <<'EOF'
#!/usr/bin/env bash
printf '%s|%s\n' "${CLOUDSDK_AUTH_ACCESS_TOKEN-UNSET}" "${CLOUDSDK_CONFIG-}" >> "$STUB_LOG"
exit 0
EOF
chmod +x "$SCRATCH/bin/bq"

printf '{ "gcp": {"personal_project":"example-project"}, "logging": {"enabled":true, "heartbeat_enabled":true, "gcloud_config_dir":"%s/gcloud-vault", "offset_state_dir":"%s/offsets"} }\n' "$SCRATCH" "$SCRATCH" > "$SCRATCH/cfg.json"
export SESSION_VAULT_CONFIG="$SCRATCH/cfg.json"
export PATH="$SCRATCH/bin:$PATH"
export CLOUDSDK_AUTH_ACCESS_TOKEN="proxy-inject"
unset VAULT_DRY_RUN

# check <label>: the hook called bq at least once, every call without the token, as the vault config.
check() {
  if [ ! -s "$STUB_LOG" ]; then echo "FAIL: $1 never called bq"; fail=1; return; fi
  if grep -qv "^UNSET|$SCRATCH/gcloud-vault\$" "$STUB_LOG"; then
    echo "FAIL: $1 called bq with the ambient access token or the wrong config: $(head -n 1 "$STUB_LOG")"
    fail=1
  fi
}

echo "--- prompt hook ---"
export STUB_LOG="$SCRATCH/prompt.log"
printf '%s' '{"session_id":"aaaa1111","prompt":"hello vault","cwd":"/tmp/proj"}' \
  | VAULT_OS=Linux bash "$SV/bq-log-prompt.sh"
check "prompt hook"

echo "--- response hook ---"
export STUB_LOG="$SCRATCH/response.log"
TR="$SCRATCH/t.jsonl"
printf '%s\n' '{"type":"assistant","message":{"role":"assistant","content":[{"type":"text","text":"hi there"}],"model":"claude-x"},"uuid":"u1","timestamp":"2026-09-10T00:00:00.000000Z"}' > "$TR"
printf '{"session_id":"bbbb2222","transcript_path":"%s","cwd":"/tmp/proj"}' "$TR" | bash "$SV/bq-log-response.sh"
check "response hook"

echo "--- heartbeat ---"
export STUB_LOG="$SCRATCH/heartbeat.log"
PROJ="$SCRATCH/projects/proj1"
mkdir -p "$PROJ"
printf '%s\n' '{"type":"assistant","cwd":"/tmp/proj","gitBranch":"main"}' > "$PROJ/11111111-1111-1111-1111-111111111111.jsonl"
VAULT_PROJECTS_DIR="$SCRATCH/projects" bash "$SV/session-heartbeat.sh" >/dev/null 2>&1
check "heartbeat"

echo "--- python syncers drop the token before any bq/gcloud call ---"
for py in vault-flush-offsets.py sync-subagents-to-bq.py sync-codex-transcripts-to-bq.py backup-transcripts-to-gcs.py; do
  grep -q 'os.environ.pop("CLOUDSDK_AUTH_ACCESS_TOKEN", None)' "$SV/$py" \
    || { echo "FAIL: $py does not drop CLOUDSDK_AUTH_ACCESS_TOKEN"; fail=1; }
done
grep -q 'unset CLOUDSDK_AUTH_ACCESS_TOKEN' "$SV/sync-transcripts-to-bq.sh" \
  || { echo "FAIL: sync-transcripts-to-bq.sh does not drop CLOUDSDK_AUTH_ACCESS_TOKEN"; fail=1; }

if [ "$fail" -eq 0 ]; then
  echo "PASS: access token"
else
  exit 1
fi
