#!/usr/bin/env bash
# Regression: a transcript line that jq cannot read (broken JSON, or a bare string, number, array
# or boolean) must not stop either writer. Both skip and log it, store every other row, and report
# the count. Before the fix, the bulk sync kept only the rows before the bad line, and the Stop hook
# never moved its offset past it (found 2026-11-25, session stuck since 2026-10-15).
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SV="$(cd "$DIR/.." && pwd)"
fail=0

SCRATCH="$(mktemp -d)"
trap 'rm -rf "$SCRATCH"' EXIT

no() { echo "FAIL: $1"; fail=1; }

# Lines 1 and 8 are good records; lines 2-6 are the five bad shapes; line 7 is a bare null (jq
# reads it, the row builders drop it); line 9 is a good record with a uuid after all of them.
write_transcript() {
  {
    printf '%s\n' '{"type":"user","timestamp":"2026-10-15T10:00:00.000Z","cwd":"/tmp/proj","message":{"role":"user","content":"before the bad lines"},"uuid":"u-before"}'
    printf '%s\n' '{"type":"assistant","message":{"content":[{"type":"text","text":"cut off'
    printf '%s\n' '"a bare string"'
    printf '%s\n' '42'
    printf '%s\n' '[1,2]'
    printf '%s\n' 'true'
    printf '%s\n' 'null'
    printf '%s\n' '{"type":"assistant","timestamp":"2026-10-15T10:01:00.000Z","message":{"role":"assistant","content":[{"type":"text","text":"after the bad lines"}]},"uuid":"u-after"}'
    printf '%s\n' '{"type":"user","timestamp":"2026-10-16T03:17:00.000Z","message":{"role":"user","content":"last prompt"},"uuid":"u-last"}'
  } > "$1"
}

# ---------------------------------------------------------------- the line filter on its own
echo "--- lib/skip-bad-lines.py keeps line numbers and reports each bad line ---"
write_transcript "$SCRATCH/t0.jsonl"
python3 "$SV/lib/skip-bad-lines.py" --base 100 --report "$SCRATCH/r0.txt" < "$SCRATCH/t0.jsonl" > "$SCRATCH/c0.jsonl"
[ "$(wc -l < "$SCRATCH/c0.jsonl" | tr -d ' ')" = 9 ] || no "filter changed the line count"
[ "$(sed -n 2,6p "$SCRATCH/c0.jsonl" | tr -d '\n')" = "" ] || no "filter did not blank lines 2-6"
cmp -s <(sed -n '1p;7,9p' "$SCRATCH/t0.jsonl") <(sed -n '1p;7,9p' "$SCRATCH/c0.jsonl") || no "filter changed a good line"
[ "$(cut -d' ' -f1 "$SCRATCH/r0.txt" | paste -sd, -)" = "line=102,line=103,line=104,line=105,line=106" ] \
  || { no "report line numbers"; cat "$SCRATCH/r0.txt"; }
[ "$(cut -d' ' -f3 "$SCRATCH/r0.txt" | paste -sd, -)" = "reason=not-json,reason=json-string,reason=json-number,reason=json-array,reason=json-boolean" ] \
  || { no "report reasons"; cat "$SCRATCH/r0.txt"; }
grep -q 'cut off\|bare string' "$SCRATCH/r0.txt" && no "report holds line content"
# jq 1.7+ reads NaN, so it is not a bad line even though Python rejects it (older jq may not).
if printf '%s\n' '{"x":NaN}' | jq -e . >/dev/null 2>&1; then
  printf '%s\n' '{"x":NaN}' | python3 "$SV/lib/skip-bad-lines.py" | grep -q NaN || no "a line jq reads (NaN) was blanked"
fi
# Python reads these but jq 1.7 does not: jq must decide, or one such line still stops jq.
[ -z "$(printf '%s\n' '{"a":"\ud800"}' | python3 "$SV/lib/skip-bad-lines.py" | tr -d '\n')" ] \
  || printf '%s\n' '{"a":"\ud800"}' | jq -e . >/dev/null 2>&1 || no "a lone surrogate escape jq rejects was kept"
deep=$(python3 -c 'print("{\"a\":" + "[" * 300 + "]" * 300 + "}")')
[ -z "$(printf '%s\n' "$deep" | python3 "$SV/lib/skip-bad-lines.py" | tr -d '\n')" ] \
  || printf '%s\n' "$deep" | jq -e . >/dev/null 2>&1 || no "a line nested past jq's depth limit was kept"
# Many lines that only jq reads: none is blanked (no cap that turns a readable line into a skip).
printf '%s\n' '{"x":NaN}' | jq -e . >/dev/null 2>&1 && for i in $(seq 1 250); do printf '{"n":%s,"x":NaN}\n' "$i"; done > "$SCRATCH/nan.jsonl"
[ ! -s "$SCRATCH/nan.jsonl" ] || [ "$(python3 "$SV/lib/skip-bad-lines.py" < "$SCRATCH/nan.jsonl" | grep -c NaN)" = 250 ] || no "a readable line was blanked after many jq checks"
# Duplicate keys: Python keeps only the last value, so jq must judge the line.
[ -z "$(printf '%s\n' '{"x":"\ud800","x":"ok"}' | python3 "$SV/lib/skip-bad-lines.py" | tr -d '\n')" ] \
  || printf '%s\n' '{"x":"\ud800","x":"ok"}' | jq -e . >/dev/null 2>&1 || no "a duplicate-key line jq rejects was kept"
# Two values on one line would give jq two records for one line number: blank it.
[ -z "$(printf '%s\n' '{} {}' | python3 "$SV/lib/skip-bad-lines.py" | tr -d '\n')" ] || no "two values on one line were kept"

# ---------------------------------------------------------------- Stop hook
printf '{ "gcp": {"personal_project":"example-project"}, "logging": {"enabled":true, "offset_state_dir":"%s/state/offsets"} }\n' "$SCRATCH" > "$SCRATCH/cfg.json"
export SESSION_VAULT_CONFIG="$SCRATCH/cfg.json"
mkdir -p "$SCRATCH/bin"
cat > "$SCRATCH/bin/bq" <<'EOF'
#!/usr/bin/env bash
for a in "$@"; do last="$a"; done
case " $* " in *" insert "*) cat "$last" >> "$BQ_CAPTURE" ;; esac
exit 0
EOF
chmod +x "$SCRATCH/bin/bq"
export BQ_CAPTURE="$SCRATCH/inserted.ndjson"

echo "--- Stop hook, dry run: rows after the bad lines are selected, skips are listed ---"
write_transcript "$SCRATCH/t1.jsonl"
out=$(printf '{"session_id":"aaaa0001","transcript_path":"%s","cwd":"/tmp/proj"}' "$SCRATCH/t1.jsonl" \
  | VAULT_DRY_RUN=1 PATH="$SCRATCH/bin:$PATH" bash "$SV/bq-log-response.sh")
rows=$(printf '%s\n' "$out" | grep -v '^\[dry-run\]')
[ "$(printf '%s\n' "$rows" | jq -r '.uuid' | paste -sd, -)" = "u-before,u-after,u-last" ] \
  || { no "dry run rows"; printf '%s\n' "$out"; }
[ "$(printf '%s\n' "$out" | grep -c '^\[dry-run\] skipped transcript line=')" = 5 ] || { no "dry run skip lines"; printf '%s\n' "$out"; }
[ -f "$SCRATCH/state/offsets/aaaa0001" ] && no "dry run moved the offset"

echo "--- Stop hook, insert: offset moves past the bad lines, each skip logged once ---"
out=$(printf '{"session_id":"aaaa0002","transcript_path":"%s","cwd":"/tmp/proj"}' "$SCRATCH/t1.jsonl" \
  | PATH="$SCRATCH/bin:$PATH" bash "$SV/bq-log-response.sh")
[ "$(cat "$SCRATCH/state/offsets/aaaa0002" 2>/dev/null)" = 9 ] || no "offset did not reach line 9"
[ "$(jq -r '.uuid' "$BQ_CAPTURE" 2>/dev/null | paste -sd, -)" = "u-before,u-after,u-last" ] \
  || { no "inserted rows"; cat "$BQ_CAPTURE" 2>/dev/null; }
LOG="$SCRATCH/state/vault-skipped-lines.log"
[ "$(grep -c 'session=aaaa0002' "$LOG" 2>/dev/null)" = 5 ] || { no "skip log entries"; cat "$LOG" 2>/dev/null; }
grep -q 'session=aaaa0002 line=2 bytes=[0-9]* reason=not-json' "$LOG" 2>/dev/null || no "skip log format"
# A later turn adds a line: the old skips are not logged again.
printf '%s\n' '{"type":"user","timestamp":"2026-10-16T03:18:00.000Z","message":{"role":"user","content":"one more"},"uuid":"u-more"}' >> "$SCRATCH/t1.jsonl"
printf '{"session_id":"aaaa0002","transcript_path":"%s","cwd":"/tmp/proj"}' "$SCRATCH/t1.jsonl" \
  | PATH="$SCRATCH/bin:$PATH" bash "$SV/bq-log-response.sh"
[ "$(grep -c 'session=aaaa0002' "$LOG")" = 5 ] || no "skips logged twice"
[ "$(cat "$SCRATCH/state/offsets/aaaa0002")" = 10 ] || no "offset did not reach line 10"

echo "--- Stop hook, two insert groups: the cover keeps the numbering, each skip logged once ---"
# 602 lines: rows on every line but 300 and 551 (bad). The row filter sends 500 rows per insert, so
# run one stores lines 1-501 (offset 501, line 300 logged), run two stores the rest (line 551 logged).
python3 - "$SCRATCH/t3.jsonl" <<'PY'
import json, sys
with open(sys.argv[1], "w") as f:
    for n in range(1, 603):
        if n in (300, 551):
            f.write("[%d]\n" % n)
        else:
            f.write(json.dumps({"type": "user", "timestamp": "2026-10-15T10:00:00.000Z",
                                "message": {"role": "user", "content": "row %d" % n},
                                "uuid": "g-%d" % n}) + "\n")
PY
: > "$BQ_CAPTURE"
printf '{"session_id":"aaaa0004","transcript_path":"%s","cwd":"/tmp/proj"}' "$SCRATCH/t3.jsonl" \
  | PATH="$SCRATCH/bin:$PATH" bash "$SV/bq-log-response.sh"
[ "$(cat "$SCRATCH/state/offsets/aaaa0004" 2>/dev/null)" = 501 ] || no "first group did not cover to line 501"
[ "$(wc -l < "$BQ_CAPTURE" | tr -d ' ')" = 500 ] || no "first insert was not 500 rows"
{ [ "$(grep -c 'session=aaaa0004' "$LOG")" = 1 ] && grep -q 'session=aaaa0004 line=300 ' "$LOG"; } \
  || { no "after run one only line 300 should be logged"; grep aaaa0004 "$LOG"; }
printf '{"session_id":"aaaa0004","transcript_path":"%s","cwd":"/tmp/proj"}' "$SCRATCH/t3.jsonl" \
  | PATH="$SCRATCH/bin:$PATH" bash "$SV/bq-log-response.sh"
[ "$(cat "$SCRATCH/state/offsets/aaaa0004" 2>/dev/null)" = 602 ] || no "second group did not cover to line 602"
[ "$(jq -r '.uuid' "$BQ_CAPTURE" | sort -u | wc -l | tr -d ' ')" = 600 ] || no "not every readable row was stored exactly once"
[ "$(jq -r '.uuid' "$BQ_CAPTURE" | wc -l | tr -d ' ')" = 600 ] || no "a row was stored twice"
[ "$(grep 'session=aaaa0004' "$LOG" | sed 's/.* line=\([0-9]*\) .*/\1/' | paste -sd, -)" = "300,551" ] \
  || { no "skips across two groups not logged exactly once each"; grep aaaa0004 "$LOG"; }

echo "--- Stop hook: a half-written last line is not read (offset stops before it) ---"
write_transcript "$SCRATCH/t2.jsonl"
printf '%s' '{"type":"user","message":{"content":"still being wri' >> "$SCRATCH/t2.jsonl"
printf '{"session_id":"aaaa0003","transcript_path":"%s","cwd":"/tmp/proj"}' "$SCRATCH/t2.jsonl" \
  | PATH="$SCRATCH/bin:$PATH" bash "$SV/bq-log-response.sh"
[ "$(cat "$SCRATCH/state/offsets/aaaa0003" 2>/dev/null)" = 9 ] || no "offset should stop at the last complete line"
grep -q 'session=aaaa0003 line=10' "$LOG" && no "the half-written last line was logged as skipped"

# ---------------------------------------------------------------- bulk sync
echo "--- bulk sync: every readable row loads, the skip count is reported ---"
export HOME="$SCRATCH/home"
UUID_BAD="44444444-4444-4444-8444-444444444444"
UUID_EXCL="55555555-5555-4555-8555-555555555555"
mkdir -p "$HOME/.claude/projects/-tmp-proj" "$HOME/.claude/projects/-tmp-private"
write_transcript "$HOME/.claude/projects/-tmp-proj/$UUID_BAD.jsonl"
# An excluded project whose only cwd sat on a broken line, under a hyphenated path the
# reconstruction cannot match: with excludes active, fail closed (never upload it).
UUID_HYPH="12345678-1234-4123-8123-123456789012"
mkdir -p "$HOME/.claude/projects/-tmp-secret-proj"
{ printf '%s\n' '{"type":"user","cwd":"/tmp/secret-proj","message":{"content":"cut'
  printf '%s\n' '{"type":"assistant","timestamp":"2026-10-15T10:00:00.000Z","message":{"role":"assistant","content":[{"type":"text","text":"hyphen secret"}]}}'
} > "$HOME/.claude/projects/-tmp-secret-proj/$UUID_HYPH.jsonl"
# An excluded project whose FIRST line is bad: the exclude check must still find its cwd.
{ printf '%s\n' '"leading junk"'
  printf '%s\n' '{"type":"user","timestamp":"2026-10-15T10:00:00.000Z","cwd":"/tmp/private","message":{"role":"user","content":"private prompt"}}'
} > "$HOME/.claude/projects/-tmp-private/$UUID_EXCL.jsonl"
# A live session: its half-written last line is not counted as a bad line.
printf '%s' '{"type":"user","message":{"content":"still being wri' >> "$HOME/.claude/projects/-tmp-proj/$UUID_BAD.jsonl"
UUID_NONL="77777777-7777-4777-8777-777777777777"
{ printf '%s\n' '{"type":"user","timestamp":"2026-10-15T10:00:00.000Z","message":{"role":"user","content":"first"}}'
  printf '%s' '{"type":"user","timestamp":"2026-10-15T10:00:01.000Z","message":{"role":"user","content":"no newline at the end"}}'
} > "$HOME/.claude/projects/-tmp-proj/$UUID_NONL.jsonl"
# A file jq still cannot read after the filter (a builder error) loads nothing, not a part.
UUID_PART="66666666-6666-4666-8666-666666666666"
{ printf '%s\n' '{"type":"user","timestamp":"2026-10-15T10:00:00.000Z","message":{"role":"user","content":"part one"}}'
  printf '%s\n' '{"type":"user","timestamp":"2026-10-15T10:00:01.000Z","message":"a string where an object belongs"}'
  printf '%s\n' '{"type":"user","timestamp":"2026-10-15T10:00:02.000Z","message":{"role":"user","content":"part two"}}'
} > "$HOME/.claude/projects/-tmp-proj/$UUID_PART.jsonl"
printf '%s\n' '{ "gcp": {"personal_project":"example-project"}, "logging": {"enabled":true, "exclude_project_globs":["/tmp/private","/tmp/secret-proj"]} }' > "$SCRATCH/sync-cfg.json"
cat > "$SCRATCH/bin/bq" <<'EOF'
#!/usr/bin/env bash
for a in "$@"; do last="$a"; done
case " $* " in
  *" query "*) echo "session_id" ;;
  *" load "*) cp "$last" "$BQ_LOADED" ;;
esac
exit 0
EOF
chmod +x "$SCRATCH/bin/bq"
export BQ_LOADED="$SCRATCH/loaded.ndjson"
SESSION_VAULT_CONFIG="$SCRATCH/sync-cfg.json" PATH="$SCRATCH/bin:$PATH" bash "$SV/sync-transcripts-to-bq.sh" > "$SCRATCH/sync.log" 2>&1
# The bulk parser stores no uuid, so match the rows by content.
[ "$(jq -r 'select(.session_id=="'"$UUID_BAD"'") | .content' "$BQ_LOADED" 2>/dev/null | paste -sd, -)" = "before the bad lines,after the bad lines,last prompt" ] \
  || { no "sync did not load every readable row"; cat "$SCRATCH/sync.log"; }
grep -q "$UUID_EXCL" "$BQ_LOADED" 2>/dev/null && no "excluded project uploaded (bad first line hid its cwd)"
grep -q "$UUID_PART" "$BQ_LOADED" 2>/dev/null && no "a file jq could not read was part-loaded"
grep -q "jq could not read $UUID_PART - not loaded" "$SCRATCH/sync.log" || no "the unread file was not reported"
# The half-written last line is reported as partial (it was never a whole record), not hidden.
grep -q "$UUID_BAD: lines 2,3,4,5,6,10" "$SCRATCH/sync.log" || { no "the partial last line was not reported"; cat "$SCRATCH/sync.log"; }
# A complete last record with no newline is still loaded (the old parser read it).
grep -q '"content":"no newline at the end"' "$BQ_LOADED" || no "a complete last record without a newline was dropped"
grep -q "$UUID_HYPH" "$BQ_LOADED" 2>/dev/null && no "an excluded project with its cwd on a broken line was uploaded"
grep -q "Skipped lines: 6 in 1 transcript" "$SCRATCH/sync.log" || { no "sync skip summary"; cat "$SCRATCH/sync.log"; }
grep -q "$UUID_BAD: lines 2,3,4,5,6," "$SCRATCH/sync.log" || { no "sync per-file skip line"; cat "$SCRATCH/sync.log"; }

if [ "$fail" -eq 0 ]; then
  echo "PASS: bad transcript lines are skipped, logged and counted; every other row is stored"
else
  exit 1
fi
