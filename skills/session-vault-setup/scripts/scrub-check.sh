#!/usr/bin/env bash
# scrub-check.sh - fail if any personal identifier survives
# anywhere in the shippable session-vault-setup tree. Run as a gate before the PR.
set -uo pipefail

# Default skill root = one level up from scripts/ (session-vault-setup/).
SCRIPTS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_DIR="$(cd "$SCRIPTS_DIR/.." && pwd)"
ROOTS=("$@")
if [ "${#ROOTS[@]}" -eq 0 ]; then ROOTS=("$SKILL_DIR"); fi
# A missing root would scan nothing and PASS, so refuse it.
for root in "${ROOTS[@]}"; do
  [ -d "$root" ] || { echo "SCRUB FAIL - not a directory: $root"; exit 1; }
done

# Forbidden literals (personal to the source install; none may ship).
PATTERNS='your-personal-project|your-secret-handle|yourname@example\.com'

# Exclude this script (it necessarily contains the patterns) and editor backups.
# grep exits 0 = matches, 1 = no matches, 2+ = it could not scan (stderr stays visible).
hits="$(grep -rInE "$PATTERNS" "${ROOTS[@]}" \
          --exclude='scrub-check.sh' \
          --exclude='*.bak' \
          --exclude-dir='__pycache__')"
grc=$?
if [ "$grc" -ge 2 ]; then
  echo "SCRUB FAIL - scan error (grep exit $grc)"
  # grep can find matches AND hit a read error in one run; show the matches too.
  if [ -n "$hits" ]; then echo "$hits"; fi
  exit 1
fi

if [ -n "$hits" ]; then
  echo "SCRUB FAIL - personal identifiers found in the shippable tree:"
  echo "$hits"
  exit 1
fi
echo "PASS: scrub (no personal identifiers in ${ROOTS[*]})"
