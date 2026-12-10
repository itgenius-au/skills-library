#!/usr/bin/env bash
# Regression for scrub-check.sh: PASS on a clean tree, FAIL on a planted identifier, FAIL on a
# missing root, and FAIL (not PASS) when grep itself errors.
set -uo pipefail

SV="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRUB="$SV/scrub-check.sh"
fail=0

SCRATCH="$(mktemp -d)" || { echo "FAIL: mktemp"; exit 1; }
trap 'rm -rf "$SCRATCH"' EXIT
mkdir -p "$SCRATCH/clean" "$SCRATCH/dirty" "$SCRATCH/bin" || { echo "FAIL: fixture dirs"; exit 1; }
echo "nothing personal here" > "$SCRATCH/clean/ok.txt" || { echo "FAIL: fixture write"; exit 1; }
# Build the identifier at runtime so this file never holds it (the scrub scans this tree too).
printf '%s-%s\n' "your-personal" "project" > "$SCRATCH/dirty/leak.txt" || { echo "FAIL: fixture write"; exit 1; }

echo "--- clean root passes ---"
out="$(bash "$SCRUB" "$SCRATCH/clean" 2>&1)"; rc=$?
{ [ "$rc" -eq 0 ] && [[ "$out" == *"PASS: scrub"* ]]; } || { echo "FAIL: clean root (rc=$rc): $out"; fail=1; }

echo "--- planted identifier fails ---"
out="$(bash "$SCRUB" "$SCRATCH/dirty" 2>&1)"; rc=$?
{ [ "$rc" -eq 1 ] && [[ "$out" == *"personal identifiers found"* ]] && [[ "$out" == *"leak.txt"* ]]; } \
  || { echo "FAIL: planted identifier (rc=$rc): $out"; fail=1; }

echo "--- missing root fails ---"
out="$(bash "$SCRUB" "$SCRATCH/no-such-dir" 2>&1)"; rc=$?
{ [ "$rc" -eq 1 ] && [[ "$out" == *"not a directory"* ]]; } || { echo "FAIL: missing root (rc=$rc): $out"; fail=1; }

echo "--- grep scan error fails ---"
printf '#!/usr/bin/env bash\necho "grep: simulated read error" >&2\nexit 2\n' > "$SCRATCH/bin/grep"
chmod +x "$SCRATCH/bin/grep"
out="$(PATH="$SCRATCH/bin:$PATH" bash "$SCRUB" "$SCRATCH/clean" 2>&1)"; rc=$?
{ [ "$rc" -eq 1 ] && [[ "$out" == *"scan error"* ]]; } || { echo "FAIL: grep error not caught (rc=$rc): $out"; fail=1; }

echo "--- grep matches plus a scan error: fails and still shows the matches ---"
printf '#!/usr/bin/env bash\necho "%s/x.txt:1:matched line"\necho "grep: simulated read error" >&2\nexit 2\n' "$SCRATCH/clean" > "$SCRATCH/bin/grep"
out="$(PATH="$SCRATCH/bin:$PATH" bash "$SCRUB" "$SCRATCH/clean" 2>&1)"; rc=$?
{ [ "$rc" -eq 1 ] && [[ "$out" == *"scan error"* ]] && [[ "$out" == *"matched line"* ]]; } \
  || { echo "FAIL: matches hidden on scan error (rc=$rc): $out"; fail=1; }

if [ "$fail" -eq 0 ]; then
  echo "PASS: scrub-check (clean passes; identifier, missing root and grep errors fail)"
else
  exit 1
fi
