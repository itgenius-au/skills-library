#!/usr/bin/env bash
# Regression: the bulk sync must never stamp an untimed transcript line with the sync-time
# clock when the file has timestamps. Untimed lines (file-history snapshots) inherit the
# nearest earlier timestamp; a leading untimed line inherits the file's first timestamp. Only
# a file with no timestamps at all falls back to the clock. Runs the real parser
# (lib/parse-transcript.jq) over fixtures, exactly as sync-transcripts-to-bq.sh invokes it.
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SV="$(cd "$DIR/.." && pwd)"
fail=0

SCRATCH="$(mktemp -d)"
trap 'rm -rf "$SCRATCH"' EXIT

# Same two-step call as the sync script: first timestamp in the file, then the parser.
parse() {
  local f="$1" first_ts
  first_ts=$(jq -r 'select((.timestamp // "") | type == "string" and test("^[0-9]{4}")) | .timestamp' \
    "$f" | head -n 1 || true)
  jq -c -n --arg sid "00000000-0000-4000-8000-000000000000" --arg pdir "/tmp/proj" \
    --arg machine "test-box" --arg first_ts "${first_ts:-}" -f "$SV/lib/parse-transcript.jq" "$f"
}

expect() {
  local name="$1" got="$2" want="$3"
  if [ "$got" != "$want" ]; then
    echo "FAIL: $name"
    echo "  want: $want"
    echo "  got:  $got"
    fail=1
  fi
}

# Fixture 1: a leading snapshot, a snapshot between two timed lines, then a later timed line.
cat > "$SCRATCH/timed.jsonl" <<'EOF'
{"type":"file-history-snapshot","messageId":"m0","snapshot":{"trackedFileBackups":{},"timestamp":"ignored"},"isSnapshotUpdate":false}
{"type":"user","timestamp":"2026-08-21T10:00:00.000Z","message":{"role":"user","content":"first prompt"}}
{"type":"assistant","timestamp":"2026-08-21T10:05:00.000Z","message":{"role":"assistant","content":[{"type":"text","text":"first answer"}]}}
{"type":"file-history-snapshot","messageId":"m1","snapshot":{"trackedFileBackups":{"a.py":{}}},"isSnapshotUpdate":true}
{"type":"user","timestamp":"2026-08-22T09:00:00.000Z","message":{"role":"user","content":"next day"}}
EOF

got=$(parse "$SCRATCH/timed.jsonl" | jq -r '.timestamp' | paste -sd ' ' -)
expect "untimed lines inherit neighbouring timestamps" "$got" \
  "2026-08-21T10:00:00.000Z 2026-08-21T10:00:00.000Z 2026-08-21T10:05:00.000Z 2026-08-21T10:05:00.000Z 2026-08-22T09:00:00.000Z"

today=$(date -u +%Y-%m-%d)
if parse "$SCRATCH/timed.jsonl" | jq -r '.timestamp' | grep -q "^$today"; then
  echo "FAIL: a row from a timed file was stamped with today's date ($today)"
  fail=1
fi

got=$(parse "$SCRATCH/timed.jsonl" | jq -r '.role' | paste -sd ' ' -)
expect "row order and roles preserved" "$got" \
  "file-history-snapshot user assistant file-history-snapshot user"

# Fixture 2: no timestamps anywhere - the clock is the only honest fallback.
cat > "$SCRATCH/untimed.jsonl" <<'EOF'
{"type":"file-history-snapshot","messageId":"m0","snapshot":{"trackedFileBackups":{}},"isSnapshotUpdate":false}
{"type":"user","message":{"role":"user","content":"no clock on this one"}}
EOF

got=$(parse "$SCRATCH/untimed.jsonl" | jq -r '.timestamp' | cut -c1-10 | sort -u | paste -sd ' ' -)
expect "a file with no timestamps at all falls back to the clock" "$got" "$today"

# Fixture 3: progress and empty lines are still dropped (behaviour carried over unchanged).
cat > "$SCRATCH/noise.jsonl" <<'EOF'
{"type":"progress","timestamp":"2026-08-21T10:00:00.000Z","message":{"content":"tick"}}
{"type":"user","timestamp":"2026-08-21T10:01:00.000Z","message":{"role":"user","content":""}}
{"type":"user","timestamp":"2026-08-21T10:02:00.000Z","message":{"role":"user","content":"kept"}}
EOF

got=$(parse "$SCRATCH/noise.jsonl" | jq -r '.content' | paste -sd ' ' -)
expect "progress and empty rows are dropped" "$got" "kept"

if [ "$fail" -eq 0 ]; then
  echo "PASS: sync timestamps (untimed lines inherit the file's own timeline)"
else
  exit 1
fi
