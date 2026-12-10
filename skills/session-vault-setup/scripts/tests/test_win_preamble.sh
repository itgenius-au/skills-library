#!/usr/bin/env bash
# Regression: on Windows, Claude Code and Task Scheduler start the vault
# scripts with a bare PATH where python3 is the Microsoft Store placeholder. Each script must put
# its own bin/ first and export PYTHONUTF8=1 there, and change nothing on Linux. Setup's
# self-test must run the hooks with that bare PATH on Windows.
set -uo pipefail

SV="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
fail=0
SCRATCH="$(mktemp -d)"
trap 'rm -rf "$SCRATCH"' EXIT

REAL_PY="$(command -v python3)" || { echo "FAIL: no python3 for the test"; exit 1; }
INST="$SCRATCH/inst"
mkdir -p "$INST/bin" "$SCRATCH/stub"
cp "$SV"/*.sh "$SV"/*.py "$INST/" || { echo "FAIL: copy scripts"; exit 1; }
cp -R "$SV/lib" "$INST/" || { echo "FAIL: copy lib"; exit 1; }
# bin/python3 records that it ran and what PYTHONUTF8 it saw, then runs the real python.
# shellcheck disable=SC2016  # the ${...} and "$@" belong in the written shim
printf '#!/bin/sh\nprintf "%%s\\n" "${PYTHONUTF8:-unset}" >> "%s"\nexec "%s" "$@"\n' \
  "$SCRATCH/marker" "$REAL_PY" > "$INST/bin/python3"
# The Store placeholder: found first on the bare PATH, runs nothing.
printf '#!/bin/sh\nexit 49\n' > "$SCRATCH/stub/python3"
chmod +x "$INST/bin/python3" "$SCRATCH/stub/python3"
printf '%s\n' '{ "logging": { "enabled": false } }' > "$SCRATCH/off.json"

for s in bq-log-prompt.sh bq-log-response.sh sync-transcripts-to-bq.sh session-heartbeat.sh; do
  echo "--- $s: Windows puts bin/ first and sets PYTHONUTF8=1 ---"
  : > "$SCRATCH/marker"
  printf '{}' | env -i HOME="$SCRATCH" SESSION_VAULT_CONFIG="$SCRATCH/off.json" VAULT_OS='MINGW64_NT-10.0' \
    PATH="$SCRATCH/stub:/usr/bin:/bin" bash "$INST/$s" >/dev/null 2>&1
  grep -qx '1' "$SCRATCH/marker" || { echo "FAIL: $s did not run bin/python3 with PYTHONUTF8=1 on Windows"; cat "$SCRATCH/marker"; fail=1; }

  echo "--- $s: Linux leaves PATH and PYTHONUTF8 alone ---"
  : > "$SCRATCH/marker"
  printf '{}' | env -i HOME="$SCRATCH" SESSION_VAULT_CONFIG="$SCRATCH/off.json" VAULT_OS='Linux' \
    PATH="/usr/bin:/bin" bash "$INST/$s" >/dev/null 2>&1
  [ ! -s "$SCRATCH/marker" ] || { echo "FAIL: $s ran bin/python3 on Linux"; fail=1; }
done

echo "--- setup self-test: Windows runs the hooks with a bare PATH, others with PATH_VALUE ---"
FNS="$SCRATCH/fns.sh"
sed -n '/^self_test() {/,/^}/p' "$SV/setup-vault.sh" > "$FNS"
grep -q '^self_test() {' "$FNS" || { echo "FAIL: self_test not found in setup-vault.sh"; exit 1; }
# shellcheck disable=SC1090
. "$FNS"
# shellcheck disable=SC2317,SC2329
step(){ :; }
# shellcheck disable=SC2317,SC2329
log(){ :; }
# shellcheck disable=SC2317,SC2329
fail_exit(){ echo "FAILED: $1"; exit 1; }
# shellcheck disable=SC2317,SC2329
vault_self_test(){ printf '%s\n' "${VAULT_SELFTEST_PATH:-}" > "$SCRATCH/selftest.path"; }
# shellcheck disable=SC2034  # read by the sourced self_test()
DRY_RUN=0 INSTALL_DIR="$INST" PATH_VALUE="/opt/sdk/bin:/usr/bin:/bin"
# shellcheck disable=SC2030,SC2031,SC2034  # OS_CLASS is read by the sourced self_test()
( OS_CLASS=windows; self_test ) || { echo "FAIL: self_test failed (windows)"; fail=1; }
[ "$(cat "$SCRATCH/selftest.path")" = "/usr/bin:/bin" ] || { echo "FAIL: Windows self-test PATH is '$(cat "$SCRATCH/selftest.path")'"; fail=1; }
# shellcheck disable=SC2030,SC2031,SC2034  # OS_CLASS is read by the sourced self_test()
( OS_CLASS=linux; self_test ) || { echo "FAIL: self_test failed (linux)"; fail=1; }
[ "$(cat "$SCRATCH/selftest.path")" = "$PATH_VALUE" ] || { echo "FAIL: Linux self-test PATH changed to '$(cat "$SCRATCH/selftest.path")'"; fail=1; }

if [ "$fail" -eq 0 ]; then
  echo "PASS: windows preamble (bin/ first + UTF-8 on Windows only; self-test uses the bare PATH)"
else
  exit 1
fi
