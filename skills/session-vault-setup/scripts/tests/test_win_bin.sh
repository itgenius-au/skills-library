#!/usr/bin/env bash
# Regression: on Windows, setup copies jq into the vault's bin/, which every
# vault script puts first on PATH. A package-manager launcher (a scoop shim) does not run once it
# is copied away from its folder, so the hooks would then log nothing. The real install_win_bin()
# must keep a jq that runs, and stop loudly when the copy does not run.
set -uo pipefail

SV="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
fail=0
SCRATCH="$(mktemp -d)"
trap 'rm -rf "$SCRATCH"' EXIT

# The real install_win_bin() and python_ok(), cut out of setup-vault.sh.
FNS="$SCRATCH/fns.sh"
for fn in python_ok install_win_bin; do
  grep -q "^${fn}() " "$SV/setup-vault.sh" || { echo "FAIL: ${fn} not found in setup-vault.sh"; exit 1; }
done
grep "^python_ok() " "$SV/setup-vault.sh" >> "$FNS"
sed -n "/^install_win_bin() {/,/^}/p" "$SV/setup-vault.sh" >> "$FNS"
# shellcheck disable=SC1090
. "$FNS"
# shellcheck disable=SC2317,SC2329
log(){ printf '%s\n' "$*"; }
# shellcheck disable=SC2317,SC2329
fail_exit(){ printf 'FAILED: %s\n' "$1"; exit 1; }

# A launcher-style jq: it runs only beside its own jq.shim file, as a scoop shim does.
mkdir -p "$SCRATCH/shim" "$SCRATCH/real"
# shellcheck disable=SC2016  # the $(...) belongs in the written script, not here
printf '#!/usr/bin/env bash\n[ -f "$(dirname "$0")/jq.shim" ] || exit 1\necho jq-1.7\n' > "$SCRATCH/shim/jq"
: > "$SCRATCH/shim/jq.shim"
printf '#!/usr/bin/env bash\necho jq-1.7\n' > "$SCRATCH/real/jq"
chmod +x "$SCRATCH/shim/jq" "$SCRATCH/real/jq"

# A working bin/python3 already there, so only the jq branch runs.
new_install() {
  INSTALL_DIR="$SCRATCH/$1"
  mkdir -p "$INSTALL_DIR/bin"
  printf '#!/bin/sh\nexec python3 "$@"\n' > "$INSTALL_DIR/bin/python3"
  chmod +x "$INSTALL_DIR/bin/python3"
}

echo "--- a launcher jq that does not run once copied: setup stops, no broken copy is left ---"
new_install a
out="$( ( PATH="$SCRATCH/shim:$PATH" install_win_bin ) 2>&1 )"; rc=$?
[ "$rc" -ne 0 ] || { echo "FAIL: install_win_bin returned 0 with a jq copy that does not run"; echo "$out"; fail=1; }
echo "$out" | grep -q 'does not run on its own' || { echo "FAIL: no clear stop message"; echo "$out"; fail=1; }
[ ! -e "$INSTALL_DIR/bin/jq" ] || { echo "FAIL: the broken jq copy was left in bin/"; fail=1; }

echo "--- a launcher jq that needs this shell's PATH: setup stops (the hooks get a bare PATH) ---"
mkdir -p "$SCRATCH/pathdep" "$SCRATCH/extra"
printf '#!/usr/bin/env bash\nexec realjq-helper "$@"\n' > "$SCRATCH/pathdep/jq"
printf '#!/usr/bin/env bash\necho jq-1.7\n' > "$SCRATCH/extra/realjq-helper"
chmod +x "$SCRATCH/pathdep/jq" "$SCRATCH/extra/realjq-helper"
new_install p
out="$( ( PATH="$SCRATCH/pathdep:$SCRATCH/extra:$PATH" install_win_bin ) 2>&1 )"; rc=$?
[ "$rc" -ne 0 ] || { echo "FAIL: install_win_bin accepted a jq that runs only with this shell's PATH"; echo "$out"; fail=1; }
[ ! -e "$INSTALL_DIR/bin/jq" ] || { echo "FAIL: the PATH-dependent jq copy was left in bin/"; fail=1; }

echo "--- the python3 shim points at the base interpreter, not a virtualenv ---"
INSTALL_DIR="$SCRATCH/venvcase"; mkdir -p "$INSTALL_DIR/bin"
if python3 -m venv --without-pip "$SCRATCH/venv" >/dev/null 2>&1; then
  out="$( ( PATH="$SCRATCH/venv/bin:$SCRATCH/real:$PATH" install_win_bin ) 2>&1 )"; rc=$?
  [ "$rc" -eq 0 ] || { echo "FAIL: install_win_bin failed in a venv"; echo "$out"; fail=1; }
  grep -q "$SCRATCH/venv" "$INSTALL_DIR/bin/python3" && { echo "FAIL: the shim points into the venv"; cat "$INSTALL_DIR/bin/python3"; fail=1; }
else
  echo "  (skip: python3 -m venv is not available here)"
fi

echo "--- an existing shim that runs a virtualenv's python is rewritten to the base interpreter ---"
if [ -x "$SCRATCH/venv/bin/python3" ]; then
  INSTALL_DIR="$SCRATCH/venvshim"; mkdir -p "$INSTALL_DIR/bin"
  printf '#!/bin/sh\nexec "%s" "$@"\n' "$SCRATCH/venv/bin/python3" > "$INSTALL_DIR/bin/python3"
  chmod +x "$INSTALL_DIR/bin/python3"
  out="$( ( PATH="$SCRATCH/real:$PATH" install_win_bin ) 2>&1 )"; rc=$?
  [ "$rc" -eq 0 ] || { echo "FAIL: install_win_bin failed on an existing venv shim"; echo "$out"; fail=1; }
  grep -q "$SCRATCH/venv" "$INSTALL_DIR/bin/python3" && { echo "FAIL: the existing venv shim was kept"; fail=1; }
fi

echo "--- a standalone jq: copied, and it runs from bin/ ---"
new_install b
out="$( ( PATH="$SCRATCH/real:$PATH" install_win_bin ) 2>&1 )"; rc=$?
[ "$rc" -eq 0 ] || { echo "FAIL: install_win_bin failed with a standalone jq"; echo "$out"; fail=1; }
"$INSTALL_DIR/bin/jq" --version >/dev/null 2>&1 || { echo "FAIL: bin/jq does not run"; fail=1; }

echo "--- a broken jq already in bin/ is replaced on a re-run ---"
new_install c
printf '#!/usr/bin/env bash\nexit 1\n' > "$INSTALL_DIR/bin/jq"; chmod +x "$INSTALL_DIR/bin/jq"
out="$( ( PATH="$SCRATCH/real:$PATH" install_win_bin ) 2>&1 )"; rc=$?
[ "$rc" -eq 0 ] || { echo "FAIL: re-run failed"; echo "$out"; fail=1; }
"$INSTALL_DIR/bin/jq" --version >/dev/null 2>&1 || { echo "FAIL: the broken bin/jq was kept"; fail=1; }

if [ "$fail" -eq 0 ]; then
  echo "PASS: win bin (bin/jq always runs, or setup stops)"
else
  exit 1
fi
