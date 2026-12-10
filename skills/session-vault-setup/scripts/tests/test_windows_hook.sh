#!/usr/bin/env bash
# Regression for the Windows prompt-hook detach (trap 2). On Windows the insert must run DETACHED
# so a slow bq cold start neither stalls the prompt nor drops the row; on macOS/Linux it must stay
# SYNCHRONOUS (unchanged). Drives the real bq-log-prompt.sh with a mock bq that sleeps, and checks
# BOTH the timing (blocked vs not) and that the row still lands in each case. OS is forced via
# VAULT_OS so the branch is testable on a Linux box.
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SV="$(cd "$DIR/.." && pwd)"
fail=0

SCRATCH="$(mktemp -d)"
trap 'rm -rf "$SCRATCH"' EXIT

printf '%s\n' '{ "gcp": {"personal_project":"example-project"}, "logging": {"enabled":true, "offset_state_dir":"'"$SCRATCH"'/offsets"} }' > "$SCRATCH/cfg.json"
export SESSION_VAULT_CONFIG="$SCRATCH/cfg.json"
export VAULT_GCLOUD_CONFIG="$SCRATCH/gcloud"   # scratch: a fallthrough insert has no real creds
export STORE="$SCRATCH/store.ndjson"

# Mock bq: sleeps SLEEP_S, then records the inserted row file. The sleep models bq's cold start.
mkdir -p "$SCRATCH/bin"
cat > "$SCRATCH/bin/bq" <<'EOF'
#!/usr/bin/env bash
mode=""; for a in "$@"; do case "$a" in insert) mode=insert;; esac; done
sleep "${SLEEP_S:-3}"
if [ "$mode" = insert ]; then cat "${@: -1}" >> "$STORE" 2>/dev/null; fi
exit 0
EOF
chmod +x "$SCRATCH/bin/bq"

hook_input='{"session_id":"aaaa1111","prompt":"timing probe","cwd":"/tmp/proj"}'

run_hook() {  # run_hook OS -> prints elapsed whole seconds
  local os="$1" start end
  start=$(date +%s)
  printf '%s' "$hook_input" | PATH="$SCRATCH/bin:$PATH" SLEEP_S=3 VAULT_OS="$os" bash "$SV/bq-log-prompt.sh" >/dev/null 2>&1
  end=$(date +%s)
  echo $(( end - start ))
}

echo "--- Linux: prompt hook BLOCKS on the insert (synchronous) ---"
: > "$STORE"
lin=$(run_hook "Linux")
if [ "$lin" -lt 3 ]; then echo "FAIL: Linux hook returned in ${lin}s; expected to block ~3s"; fail=1; fi
# Give any stray background nothing; the sync path already finished, so the row is present now.
grep -q '"content":"timing probe"' "$STORE" || { echo "FAIL: Linux insert did not land"; fail=1; }

echo "--- Windows: prompt hook RETURNS before the slow insert finishes (detached) ---"
: > "$STORE"
win=$(run_hook "MINGW64_NT-10.0")
if [ "$win" -ge 3 ]; then echo "FAIL: Windows hook took ${win}s; expected to return before the 3s insert"; fail=1; fi
# The detached insert still completes in the background; wait past the sleep and confirm the row.
sleep 4
grep -q '"content":"timing probe"' "$STORE" || { echo "FAIL: Windows detached insert never landed"; fail=1; }

if [ "$fail" -eq 0 ]; then
  echo "PASS: windows prompt-hook detach (fast + non-blocking on Windows, synchronous elsewhere)"
else
  exit 1
fi
