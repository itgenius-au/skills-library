#!/usr/bin/env bash
# Regression for the Windows non-ASCII insert drop. On Windows, `bq insert TABLE FILE` reads the
# row file with Python's locale codec (cp1252) and crashes with UnicodeDecodeError on any
# non-ASCII byte (arrows, dashes, emoji), so the row never lands. For the Stop hook that also
# means the offset never advances and the next batch only grows. PYTHONUTF8=1 fixes it, so both
# hooks must export it on the Windows path. macOS/Linux must stay unchanged (no PYTHONUTF8 set).
#
# Drives the real hooks with a mock bq that behaves like Windows bq: it fails on non-ASCII input
# unless PYTHONUTF8=1. OS is forced via VAULT_OS so the branch is testable on a Linux box.
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SV="$(cd "$DIR/.." && pwd)"
fail=0

SCRATCH="$(mktemp -d)"
trap 'rm -rf "$SCRATCH"' EXIT

# The caller's environment must not mask the bug.
unset PYTHONUTF8

# person.machine_name pins the machine id: Git Bash's hostname has no -s, which would end the
# set -e response hook before its insert when this test runs on a Windows box.
printf '%s\n' '{ "person": {"machine_name":"test-box"}, "gcp": {"personal_project":"example-project"}, "logging": {"enabled":true, "offset_state_dir":"'"$SCRATCH"'/offsets"} }' > "$SCRATCH/cfg.json"
export SESSION_VAULT_CONFIG="$SCRATCH/cfg.json"
export VAULT_GCLOUD_CONFIG="$SCRATCH/gcloud"   # scratch: a fallthrough insert has no real creds
export STORE="$SCRATCH/store.ndjson"
export ENVLOG="$SCRATCH/env.log"

# Mock bq: records the PYTHONUTF8 it saw; on an insert whose row file holds any non-ASCII byte it
# fails like Windows bq does, unless PYTHONUTF8=1 (then the row lands in $STORE).
mkdir -p "$SCRATCH/bin"
cat > "$SCRATCH/bin/bq" <<'EOF'
#!/usr/bin/env bash
mode=""; for a in "$@"; do case "$a" in insert) mode=insert;; esac; done
[ "$mode" = insert ] || exit 0
f="${@: -1}"
echo "PYTHONUTF8=${PYTHONUTF8:-unset}" >> "$ENVLOG"
nonascii=$(LC_ALL=C tr -d '\000-\177' < "$f" | wc -c | tr -d ' ')
if [ "$nonascii" -gt 0 ] && [ "${PYTHONUTF8:-}" != "1" ]; then
  echo "UnicodeDecodeError: 'charmap' codec can't decode byte 0x86" >&2
  exit 1
fi
cat "$f" >> "$STORE"
exit 0
EOF
chmod +x "$SCRATCH/bin/bq"

# Non-ASCII payload: arrow, em dash, emoji (UTF-8 bytes written via printf escapes so this file
# stays ASCII).
TEXT=$(printf 'utf8 probe \342\206\222 \342\200\224 \360\237\216\211 done')
WIN_OS="MINGW64_NT-10.0"

wait_for_row() {  # wait_for_row PATTERN -> 0 once $STORE holds it (the Windows prompt insert is detached)
  local _
  for _ in 1 2 3 4 5 6 7 8 9 10; do
    grep -qF "$1" "$STORE" 2>/dev/null && return 0
    sleep 1
  done
  return 1
}

echo "--- Windows: prompt hook inserts a non-ASCII prompt ---"
: > "$STORE"; : > "$ENVLOG"
jq -n -c --arg p "$TEXT" '{session_id:"aaaa1111", prompt:$p, cwd:"/tmp/proj"}' \
  | PATH="$SCRATCH/bin:$PATH" VAULT_OS="$WIN_OS" bash "$SV/bq-log-prompt.sh" >/dev/null 2>&1
wait_for_row "utf8 probe" || { echo "FAIL: Windows prompt row with non-ASCII text never landed"; fail=1; }
grep -q '^PYTHONUTF8=1$' "$ENVLOG" || { echo "FAIL: Windows prompt hook did not pass PYTHONUTF8=1 to bq"; fail=1; }

echo "--- Windows: response hook inserts a non-ASCII batch and advances the offset ---"
: > "$STORE"; : > "$ENVLOG"
TR="$SCRATCH/t.jsonl"
jq -n -c --arg t "$TEXT" '{type:"assistant", message:{role:"assistant", content:[{type:"text", text:$t}], model:"claude-x"}, uuid:"u1", timestamp:"2026-11-14T00:00:00.000000Z"}' > "$TR"
jq -n -c '{type:"user", message:{role:"user", content:"plain ascii line"}, uuid:"u2", timestamp:"2026-11-14T00:00:01.000000Z"}' >> "$TR"
printf '{"session_id":"bbbb2222","transcript_path":"%s","cwd":"/tmp/proj"}' "$TR" \
  | PATH="$SCRATCH/bin:$PATH" VAULT_OS="$WIN_OS" bash "$SV/bq-log-response.sh" >/dev/null 2>&1
grep -qF "utf8 probe" "$STORE" || { echo "FAIL: Windows response batch with non-ASCII text never landed"; fail=1; }
grep -qF "plain ascii line" "$STORE" || { echo "FAIL: Windows response batch dropped its ASCII rows too"; fail=1; }
[ "$(cat "$SCRATCH/offsets/bbbb2222" 2>/dev/null)" = "2" ] \
  || { echo "FAIL: Windows response offset did not advance to 2 (got '$(cat "$SCRATCH/offsets/bbbb2222" 2>/dev/null)')"; fail=1; }

echo "--- Linux: hooks leave PYTHONUTF8 unset (behaviour unchanged) ---"
: > "$STORE"; : > "$ENVLOG"
printf '%s' '{"session_id":"cccc3333","prompt":"linux ascii prompt","cwd":"/tmp/proj"}' \
  | PATH="$SCRATCH/bin:$PATH" VAULT_OS="Linux" bash "$SV/bq-log-prompt.sh" >/dev/null 2>&1
TR2="$SCRATCH/t2.jsonl"
jq -n -c '{type:"assistant", message:{role:"assistant", content:[{type:"text", text:"linux ascii reply"}]}, uuid:"u3", timestamp:"2026-11-14T00:00:02.000000Z"}' > "$TR2"
printf '{"session_id":"dddd4444","transcript_path":"%s","cwd":"/tmp/proj"}' "$TR2" \
  | PATH="$SCRATCH/bin:$PATH" VAULT_OS="Linux" bash "$SV/bq-log-response.sh" >/dev/null 2>&1
grep -qF "linux ascii prompt" "$STORE" || { echo "FAIL: Linux prompt insert did not land"; fail=1; }
grep -qF "linux ascii reply" "$STORE" || { echo "FAIL: Linux response insert did not land"; fail=1; }
[ "$(grep -c . "$ENVLOG")" = "2" ] || { echo "FAIL: expected 2 Linux bq inserts, got $(grep -c . "$ENVLOG")"; fail=1; }
if grep -q '^PYTHONUTF8=1$' "$ENVLOG"; then echo "FAIL: Linux hooks set PYTHONUTF8 (must stay unchanged)"; fail=1; fi

if [ "$fail" -eq 0 ]; then
  echo "PASS: windows utf8 insert (non-ASCII rows land on Windows via PYTHONUTF8=1; Linux unchanged)"
else
  exit 1
fi
