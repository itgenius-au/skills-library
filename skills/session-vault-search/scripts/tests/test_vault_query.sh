#!/usr/bin/env bash
# Regression for vault-query.sh: the sanctioned read path must RUN read-only SELECT/WITH queries
# and REJECT anything that writes or chains a second statement, without ever invoking bq for the
# rejected cases. Uses a mock bq that records whether it was called.
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SV="$(cd "$DIR/.." && pwd)"
fail=0

SCRATCH="$(mktemp -d)"
trap 'rm -rf "$SCRATCH"' EXIT

printf '%s\n' '{ "gcp": {"personal_project":"example-project"}, "logging": {"enabled":true} }' > "$SCRATCH/cfg.json"
export SESSION_VAULT_CONFIG="$SCRATCH/cfg.json"
export CALLED="$SCRATCH/called"

mkdir -p "$SCRATCH/bin"
cat > "$SCRATCH/bin/bq" <<'EOF'
#!/usr/bin/env bash
printf 'BQ_CALLED %s\n' "$*" > "$CALLED"
exit 0
EOF
chmod +x "$SCRATCH/bin/bq"

run_q() {  # run_q ARGS... -> sets RC, leaves $CALLED iff bq ran
  rm -f "$CALLED"
  PATH="$SCRATCH/bin:$PATH" bash "$SV/vault-query.sh" "$@" >/dev/null 2>&1
  RC=$?
}

echo "--- plugin layout: SELECT runs bq via sibling setup skill ---"
[ ! -f "$SV/_vault.py" ] || { echo "FAIL: plugin layout has a local _vault.py"; fail=1; }
run_q "SELECT session_id FROM \`example-project.claude_memory_vault.messages\` LIMIT 1"
{ [ "$RC" -eq 0 ] && [ -f "$CALLED" ]; } || { echo "FAIL: SELECT did not run (rc=$RC)"; fail=1; }

echo "--- lower-case with/select still runs ---"
run_q "with x as (select 1 as a) select a from x"
{ [ "$RC" -eq 0 ] && [ -f "$CALLED" ]; } || { echo "FAIL: WITH/lowercase rejected (rc=$RC)"; fail=1; }

echo "--- INSERT is rejected, bq NOT called ---"
run_q "INSERT INTO messages (role) VALUES ('x')"
{ [ "$RC" -eq 2 ] && [ ! -f "$CALLED" ]; } || { echo "FAIL: INSERT not blocked (rc=$RC, called=$( [ -f "$CALLED" ] && echo yes || echo no))"; fail=1; }

echo "--- DELETE is rejected ---"
run_q "DELETE FROM messages WHERE 1=1"
{ [ "$RC" -eq 2 ] && [ ! -f "$CALLED" ]; } || { echo "FAIL: DELETE not blocked"; fail=1; }

echo "--- SELECT with a chained DROP is rejected ---"
run_q "SELECT 1; DROP TABLE messages"
{ [ "$RC" -eq 2 ] && [ ! -f "$CALLED" ]; } || { echo "FAIL: chained statement not blocked"; fail=1; }

echo "--- comment-in-string bypass is rejected (the '--'; DROP trick) ---"
run_q "SELECT '--'; DROP TABLE \`example-project.claude_memory_vault.messages\`"
{ [ "$RC" -eq 2 ] && [ ! -f "$CALLED" ]; } || { echo "FAIL: '--'-in-string bypass ran (rc=$RC, called=$( [ -f "$CALLED" ] && echo yes || echo no))"; fail=1; }

echo "--- block-comment bypass is rejected ---"
run_q "SELECT 1 /* -- */; DROP TABLE x"
{ [ "$RC" -eq 2 ] && [ ! -f "$CALLED" ]; } || { echo "FAIL: block-comment bypass ran"; fail=1; }

echo "--- a SELECT that embeds the word delete in a string is blocked (conservative) ---"
# We accept conservative over-blocking here: a write keyword anywhere trips the guard.
run_q "SELECT 'delete' AS note"
{ [ "$RC" -eq 2 ] && [ ! -f "$CALLED" ]; } || { echo "FAIL: keyword-in-string not blocked (rc=$RC)"; fail=1; }

echo "--- empty SQL is rejected ---"
run_q "   "
[ "$RC" -eq 2 ] || { echo "FAIL: empty SQL not rejected (rc=$RC)"; fail=1; }

echo "--- --format is passed through ---"
run_q --format=json "SELECT 1"
{ [ "$RC" -eq 0 ] && grep -q 'format=json' "$CALLED"; } || { echo "FAIL: --format not passed through"; fail=1; }

echo "--- installed layout: SELECT runs bq with adjacent _vault.py ---"
TMP="$(mktemp -d "$SCRATCH/installed.XXXXXX")"
cp "$SV/vault-query.sh" "$SV/../../session-vault-setup/scripts/_vault.py" "$TMP/"
rm -f "$CALLED"
PATH="$SCRATCH/bin:$PATH" bash "$TMP/vault-query.sh" "SELECT 1" >/dev/null 2>&1
RC=$?
{ [ "$RC" -eq 0 ] && [ -f "$CALLED" ]; } || { echo "FAIL: installed SELECT did not run (rc=$RC)"; fail=1; }

echo "--- neither layout: missing _vault.py is reported ---"
TMP="$(mktemp -d "$SCRATCH/missing.XXXXXX")"
cp "$SV/vault-query.sh" "$TMP/"
err=$(bash "$TMP/vault-query.sh" "SELECT 1" 2>&1 >/dev/null)
RC=$?
{ [ "$RC" -eq 1 ] && [[ "$err" == *"_vault.py not found"* ]]; } || { echo "FAIL: missing _vault.py diagnostic (rc=$RC, stderr=$err)"; fail=1; }

if [ "$fail" -eq 0 ]; then
  echo "PASS: vault-query read-only guard (SELECT/WITH run; writes + chained stmts blocked)"
else
  exit 1
fi
