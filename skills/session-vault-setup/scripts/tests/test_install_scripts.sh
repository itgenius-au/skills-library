#!/usr/bin/env bash
# Regression for session-vault-setup: install the real scripts and reject a missing query source.
set -uo pipefail

SV="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
fail=0
SCRATCH="$(mktemp -d)"
trap 'rm -rf "$SCRATCH"' EXIT
TMPF="$SCRATCH/install_scripts.sh"
ERR="$SCRATCH/stderr"
sed -n '/^install_scripts() {/,/^}/p' "$SV/setup-vault.sh" > "$TMPF"
# shellcheck disable=SC1090,SC1091
source "$TMPF"

# The sourced install_scripts() calls these stubs; shellcheck cannot see that.
# shellcheck disable=SC2317,SC2329
step(){ :; }
# shellcheck disable=SC2317,SC2329
log(){ :; }
# shellcheck disable=SC2317,SC2329
fail_exit(){ printf 'FAILED: %s\n' "$1" >&2; exit 1; }

echo "--- real plugin layout installs runnable query and support files ---"
# shellcheck disable=SC2034
DIR="$SV"
INSTALL_DIR="$SCRATCH/install"
# shellcheck disable=SC2034
DRY_RUN=0
( install_scripts ) 2>"$ERR"; rc=$?
[ "$rc" -eq 0 ] || { echo "FAIL: plugin install (rc=$rc)"; cat "$ERR"; fail=1; }
for file in _vault.py sync-antigravity-transcripts-to-bq.py bq-log-response.sh lib/redact.py lib/rows-filter.py lib/skip-bad-lines.py schema/messages.schema.json; do
  [ -f "$INSTALL_DIR/$file" ] || { echo "FAIL: installed $file missing"; fail=1; }
done

printf '%s\n' '{ "gcp": {"personal_project":"example-project"}, "logging": {"enabled":true, "offset_state_dir":"'"$SCRATCH"'/offsets"} }' > "$SCRATCH/cfg.json"
export SESSION_VAULT_CONFIG="$SCRATCH/cfg.json"
export CALLED="$SCRATCH/called"
export INSERTED="$SCRATCH/inserted.ndjson"
mkdir -p "$SCRATCH/bin"
cat > "$SCRATCH/bin/bq" <<'EOF'
#!/usr/bin/env bash
printf 'BQ_CALLED %s\n' "$*" > "$CALLED"
for arg in "$@"; do
  if [ "$arg" = "insert" ]; then
    cp "${@: -1}" "$INSERTED"
    break
  fi
done
exit 0
EOF
chmod +x "$SCRATCH/bin/bq"

echo "--- installed response hook filters and inserts one group ---"
TR="$SCRATCH/installed.jsonl"
printf '%s\n' '{"type":"assistant","message":{"role":"assistant","content":"installed hook row"},"uuid":"installed-1","timestamp":"2026-11-24T00:00:00.000Z"}' > "$TR"
printf '{"session_id":"abcd1234","transcript_path":"%s","cwd":"/tmp/proj"}' "$TR" \
  | PATH="$SCRATCH/bin:$PATH" bash "$INSTALL_DIR/bq-log-response.sh" >/dev/null 2>"$ERR"
rc=$?
{ [ "$rc" -eq 0 ] && grep -q '"content":"installed hook row"' "$INSERTED" 2>/dev/null; } \
  || { echo "FAIL: installed response hook did not insert its filtered group (rc=$rc)"; cat "$ERR"; fail=1; }
[ "$(cat "$SCRATCH/offsets/abcd1234" 2>/dev/null)" = "1" ] \
  || { echo "FAIL: installed response hook did not advance its offset"; fail=1; }

if [ "$fail" -eq 0 ]; then
  echo "PASS: install_scripts copies runnable filter and response-hook files"
  exit 0
else
  exit 1
fi
