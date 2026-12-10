#!/usr/bin/env bash
# Regression coverage for grouped Stop-hook inserts, stable insert IDs, offsets, and redaction.
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SV="$(cd "$DIR/.." && pwd)"
fail=0

SCRATCH="$(mktemp -d)"
trap 'rm -rf "$SCRATCH"' EXIT
SID="aaaaaaaa-1111-2222-3333-bbbbbbbbbbbb"
OFFSET_DIR="$SCRATCH/offsets"
mkdir -p "$OFFSET_DIR" "$SCRATCH/bin"

printf '{ "gcp": {"personal_project":"example-project"}, "logging": {"enabled":true, "offset_state_dir":"%s"} }\n' \
  "$OFFSET_DIR" > "$SCRATCH/cfg.json"
export SESSION_VAULT_CONFIG="$SCRATCH/cfg.json"
export VAULT_GCLOUD_CONFIG="$SCRATCH/gcloud"
export FAKE_BQ_FAIL_NEXT="$SCRATCH/fail-next"
export FAKE_PYTHON_CRLF="$SCRATCH/python-crlf"
REAL_PYTHON3=$(command -v python3)
export REAL_PYTHON3

# Emulate native Windows Python newline translation for the group manifest when requested.
cat > "$SCRATCH/bin/python3" <<'EOF'
#!/usr/bin/env bash
set -u
group_dir=""
is_rows_filter=0
previous=""
for arg in "$@"; do
  case "$arg" in */rows-filter.py) is_rows_filter=1 ;; esac
  if [ "$previous" = "--group-dir" ]; then group_dir="$arg"; fi
  previous="$arg"
done
status=0
"$REAL_PYTHON3" "$@" || status=$?
if [ "$status" -eq 0 ] && [ -f "$FAKE_PYTHON_CRLF" ] \
  && [ "$is_rows_filter" -eq 1 ] && [ -n "$group_dir" ] \
  && [ -f "$group_dir/groups.tsv" ]; then
  "$REAL_PYTHON3" -c \
    'import pathlib, sys; p = pathlib.Path(sys.argv[1]); p.write_bytes(p.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))' \
    "$group_dir/groups.tsv"
fi
exit "$status"
EOF
chmod +x "$SCRATCH/bin/python3"

# Record every argv entry and the exact file handed to bq. A marker makes precisely the next
# insert fail, after its inputs have been captured.
cat > "$SCRATCH/bin/bq" <<'EOF'
#!/usr/bin/env bash
set -u
mkdir -p "$FAKE_BQ_DIR"
count=0
[ ! -f "$FAKE_BQ_DIR/count" ] || count=$(cat "$FAKE_BQ_DIR/count")
count=$((count + 1))
printf '%s\n' "$count" > "$FAKE_BQ_DIR/count"
printf '%s\n' "$@" > "$FAKE_BQ_DIR/call-$count.args"
last=""
for arg in "$@"; do last="$arg"; done
cp "$last" "$FAKE_BQ_DIR/call-$count.ndjson"
if [ -f "$FAKE_BQ_FAIL_NEXT" ]; then
  rm -f "$FAKE_BQ_FAIL_NEXT"
  exit 1
fi
exit 0
EOF
chmod +x "$SCRATCH/bin/bq"

start_case() {
  CASE_DIR="$SCRATCH/$1"
  FAKE_BQ_DIR="$CASE_DIR/bq"
  export CASE_DIR FAKE_BQ_DIR
  mkdir -p "$CASE_DIR" "$FAKE_BQ_DIR"
  rm -f "$OFFSET_DIR/$SID" "$FAKE_BQ_FAIL_NEXT" "$FAKE_PYTHON_CRLF"
}

write_rows() {
  local path="$1" count="$2" i=1
  : > "$path"
  while [ "$i" -le "$count" ]; do
    printf '{"type":"assistant","message":{"role":"assistant","content":"row %s"},"uuid":"u%s","timestamp":"2026-11-24T00:00:00.000Z"}\n' \
      "$i" "$i" >> "$path"
    i=$((i + 1))
  done
}

write_sized_row() {
  local path="$1" target="$2" uuid="$3" content_prefix="$4"
  local prefix='{"type":"assistant","content":"'
  local suffix='","uuid":"'"$uuid"'"}'
  local padding=$((target - ${#prefix} - ${#content_prefix} - ${#suffix}))
  [ "$padding" -ge 0 ] || return 1
  {
    printf '%s%s' "$prefix" "$content_prefix"
    printf '%*s' "$padding" '' | tr ' ' x
    printf '%s\n' "$suffix"
  } >> "$path"
}

run_hook() {
  local transcript="$1"
  printf '{"session_id":"%s","transcript_path":"%s","cwd":"/tmp/proj"}' "$SID" "$transcript" \
    | PATH="$SCRATCH/bin:$PATH" bash "$SV/bq-log-response.sh" >/dev/null 2>&1
}

assert_insert_id() {
  local args="$1" start="$2"
  grep -Fxq -- '--ignore_unknown_values' "$args" \
    || { echo "FAIL: $args lacks --ignore_unknown_values"; fail=1; }
  grep -Fxq -- "--insert_id=${SID}_${start}" "$args" \
    || { echo "FAIL: $args lacks --insert_id=${SID}_${start}"; fail=1; }
}

echo "--- failed retry keeps its prefix and repeats its original rows after the tail grows ---"
start_case retry
TR="$CASE_DIR/transcript.jsonl"
write_rows "$TR" 2
touch "$FAKE_BQ_FAIL_NEXT"
run_hook "$TR"
[ ! -f "$OFFSET_DIR/$SID" ] \
  || { echo "FAIL: failed first insert created an offset"; fail=1; }
printf '%s\n' '{"type":"assistant","message":{"role":"assistant","content":"row 3"},"uuid":"u3","timestamp":"2026-11-24T00:00:00.000Z"}' >> "$TR"
run_hook "$TR"
assert_insert_id "$FAKE_BQ_DIR/call-1.args" 0
assert_insert_id "$FAKE_BQ_DIR/call-2.args" 0
retry_rows=$(wc -l < "$FAKE_BQ_DIR/call-1.ndjson" | tr -d ' ')
head -n "$retry_rows" "$FAKE_BQ_DIR/call-2.ndjson" | cmp -s - "$FAKE_BQ_DIR/call-1.ndjson" \
  || { echo "FAIL: retry did not begin with the identical rows"; fail=1; }

echo "--- a backlog larger than 500 rows lands one group per run ---"
start_case backlog
TR="$CASE_DIR/transcript.jsonl"
write_rows "$TR" 501
run_hook "$TR"
[ "$(cat "$OFFSET_DIR/$SID" 2>/dev/null)" = "500" ] \
  || { echo "FAIL: first group offset was not 500"; fail=1; }
[ "$(wc -l < "$FAKE_BQ_DIR/call-1.ndjson" | tr -d ' ')" = "500" ] \
  || { echo "FAIL: first group did not contain 500 rows"; fail=1; }
assert_insert_id "$FAKE_BQ_DIR/call-1.args" 0
run_hook "$TR"
[ "$(cat "$OFFSET_DIR/$SID" 2>/dev/null)" = "501" ] \
  || { echo "FAIL: final group offset was not the 501-line transcript length"; fail=1; }
[ "$(wc -l < "$FAKE_BQ_DIR/call-2.ndjson" | tr -d ' ')" = "1" ] \
  || { echo "FAIL: final group did not contain one row"; fail=1; }
assert_insert_id "$FAKE_BQ_DIR/call-2.args" 500

echo "--- a failed insert leaves an existing offset unchanged ---"
start_case failed
TR="$CASE_DIR/transcript.jsonl"
write_rows "$TR" 2
printf '%s\n' 1 > "$OFFSET_DIR/$SID"
touch "$FAKE_BQ_FAIL_NEXT"
run_hook "$TR"
[ "$(cat "$OFFSET_DIR/$SID" 2>/dev/null)" = "1" ] \
  || { echo "FAIL: failed insert moved the existing offset"; fail=1; }
assert_insert_id "$FAKE_BQ_DIR/call-1.args" 1

echo "--- an END group advances across trailing non-row transcript lines ---"
start_case final
TR="$CASE_DIR/transcript.jsonl"
write_rows "$TR" 1
printf '%s\n' '{"type":"system","timestamp":"2026-11-24T00:00:01.000Z"}' >> "$TR"
run_hook "$TR"
[ "$(cat "$OFFSET_DIR/$SID" 2>/dev/null)" = "2" ] \
  || { echo "FAIL: END group did not advance to the full line count"; fail=1; }
assert_insert_id "$FAKE_BQ_DIR/call-1.args" 0

echo "--- blank transcript lines are skipped without stopping later rows ---"
start_case blank-lines
TR="$CASE_DIR/transcript.jsonl"
printf '%s\n' '{"type":"assistant","message":{"role":"assistant","content":"before blank lines"},"uuid":"before-blank","timestamp":"2026-11-24T00:00:00.000Z"}' > "$TR"
printf '\n \t\r\n' >> "$TR"
printf '%s\n' '{"type":"assistant","message":{"role":"assistant","content":"after blank lines"},"uuid":"after-blank","timestamp":"2026-11-24T00:00:01.000Z"}' >> "$TR"
run_hook "$TR"
[ "$(cat "$OFFSET_DIR/$SID" 2>/dev/null)" = "4" ] \
  || { echo "FAIL: blank-line transcript did not advance to the full line count"; fail=1; }
[ "$(wc -l < "$FAKE_BQ_DIR/call-1.ndjson" 2>/dev/null | tr -d ' ')" = "2" ] \
  || { echo "FAIL: rows around blank lines were not both inserted"; fail=1; }
for uuid in before-blank after-blank; do
  [ "$(jq -r --arg uuid "$uuid" 'select(.uuid == $uuid) | .uuid' "$FAKE_BQ_DIR/call-1.ndjson" 2>/dev/null | wc -l | tr -d ' ')" = "1" ] \
    || { echo "FAIL: $uuid was not inserted exactly once"; fail=1; }
done
run_hook "$TR"
[ "$(cat "$FAKE_BQ_DIR/count" 2>/dev/null)" = "1" ] \
  || { echo "FAIL: rows around blank lines were inserted more than once"; fail=1; }

echo "--- CRLF manifests advance offsets for numeric and END cover values ---"
start_case crlf-numeric
TR="$CASE_DIR/transcript.jsonl"
write_rows "$TR" 501
touch "$FAKE_PYTHON_CRLF"
run_hook "$TR"
[ "$(cat "$OFFSET_DIR/$SID" 2>/dev/null)" = "500" ] \
  || { echo "FAIL: CRLF numeric cover did not advance the offset"; fail=1; }

start_case crlf-end
TR="$CASE_DIR/transcript.jsonl"
write_rows "$TR" 1
touch "$FAKE_PYTHON_CRLF"
run_hook "$TR"
[ "$(cat "$OFFSET_DIR/$SID" 2>/dev/null)" = "1" ] \
  || { echo "FAIL: CRLF END cover did not advance the offset"; fail=1; }

echo "--- exact jq-buffer-sized lines keep distinct line numbers and content ---"
start_case exact-buffer-lines
TR="$CASE_DIR/transcript.jsonl"
: > "$TR"
write_sized_row "$TR" 106 u1 'row 1 '
write_sized_row "$TR" 4095 u2 'row 2 '
# A literal JSON-escaped backslash (two characters) on purpose.
# shellcheck disable=SC1003
write_sized_row "$TR" 106 special 'percent %d backslash \\'
write_sized_row "$TR" 8190 u4 'row 4 '
write_sized_row "$TR" 106 u5 'row 5 '
lengths=$(awk '{ printf "%s%d", separator, length($0); separator=" " } END { print "" }' "$TR")
[ "$lengths" = "106 4095 106 8190 106" ] \
  || { echo "FAIL: exact-buffer test rows had unexpected lengths: $lengths"; fail=1; }
expected_special=$(sed -n '3p' "$TR" | jq -r '.content')
run_hook "$TR"
[ "$(cat "$OFFSET_DIR/$SID" 2>/dev/null)" = "5" ] \
  || { echo "FAIL: exact-buffer rows did not advance to line 5"; fail=1; }
run_hook "$TR"
[ "$(cat "$OFFSET_DIR/$SID" 2>/dev/null)" = "5" ] \
  || { echo "FAIL: exact-buffer rows became stuck on the next run"; fail=1; }
[ "$(cat "$FAKE_BQ_DIR/count" 2>/dev/null)" = "1" ] \
  || { echo "FAIL: exact-buffer rows were not inserted exactly once"; fail=1; }
if [ -f "$FAKE_BQ_DIR/call-1.ndjson" ]; then
  received_special=$(jq -r 'select(.uuid == "special") | .content' "$FAKE_BQ_DIR/call-1.ndjson")
  [ "$received_special" = "$expected_special" ] \
    || { echo "FAIL: percent/backslash content did not round-trip"; fail=1; }
else
  echo "FAIL: exact-buffer rows never reached bq"
  fail=1
fi

echo "--- every planted secret is masked in the file received by bq ---"
start_case redaction
TR="$CASE_DIR/transcript.jsonl"
OPENAI_KEY="sk-ant-$(printf 'A%.0s' {1..30})"
AWS_KEY="AKIA$(printf 'B%.0s' {1..16})"
BEARER_TOKEN="Bearer $(printf 'C%.0s' {1..24})"
jq -cn --arg openai "$OPENAI_KEY" --arg aws "$AWS_KEY" \
  '{type:"assistant",message:{role:"assistant",content:[{type:"text",text:("text " + $openai)},{type:"tool_use",id:"t1",name:"Read",input:{token:$aws}}]},uuid:"secret-1",timestamp:"2026-11-24T00:00:00.000Z"}' > "$TR"
jq -cn --arg bearer "$BEARER_TOKEN" \
  '{type:"user",message:{role:"user",content:[{type:"tool_result",tool_use_id:"t1",content:$bearer}]},uuid:"secret-2",timestamp:"2026-11-24T00:00:01.000Z"}' >> "$TR"
run_hook "$TR"
RECEIVED="$FAKE_BQ_DIR/call-1.ndjson"
for secret in "$OPENAI_KEY" "$AWS_KEY" "$BEARER_TOKEN"; do
  if grep -Fq -- "$secret" "$RECEIVED"; then
    echo "FAIL: planted secret reached bq unmasked"
    fail=1
  fi
done
for marker in '[REDACTED-openai-anthropic]' '[REDACTED-aws-key]' '[REDACTED-bearer]'; do
  grep -Fq -- "$marker" "$RECEIVED" \
    || { echo "FAIL: expected redaction marker $marker was absent"; fail=1; }
done

# Every attempt, including failures, carries the BigQuery flags needed for retry-safe row IDs.
for args in "$SCRATCH"/*/bq/call-*.args; do
  grep -Fxq -- '--ignore_unknown_values' "$args" \
    || { echo "FAIL: $args lacks --ignore_unknown_values"; fail=1; }
  grep -Eq -- "^--insert_id=${SID}_[0-9]+$" "$args" \
    || { echo "FAIL: $args lacks a session/start-line insert ID"; fail=1; }
done

if [ "$fail" -eq 0 ]; then
  echo "PASS: grouped Stop-hook inserts have stable IDs, exact offsets, retry identity, and redaction"
else
  exit 1
fi
