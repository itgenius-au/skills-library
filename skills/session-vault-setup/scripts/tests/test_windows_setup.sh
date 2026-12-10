#!/usr/bin/env bash
# Regression for the Windows setup branch (scheduler + CLOUDSDK_PYTHON pin). Uses VAULT_OS to force
# each OS class through `setup-vault.sh --dry-run` (no changes, no credentials) and checks the plan.
# Verifiable on Linux; the LIVE Windows run (schtasks registering, real bq) is OWED to a Windows box.
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SV="$(cd "$DIR/.." && pwd)"
fail=0

SCRATCH="$(mktemp -d)"
trap 'rm -rf "$SCRATCH"' EXIT

base_cfg='{ "gcp": {"personal_project":"example-project"}, "logging": {"enabled":true, "backup_enabled":true} }'
printf '%s\n' "$base_cfg" > "$SCRATCH/cfg.json"

dry() {  # dry OS -> writes plan to stdout
  VAULT_OS="$1" SESSION_VAULT_CONFIG="$SCRATCH/cfg.json" bash "$SV/setup-vault.sh" --dry-run 2>&1
}

echo "--- Windows: Task Scheduler branch, no cron/launchd, no heartbeat ---"
win="$(dry 'MINGW64_NT-10.0')"
echo "$win" | grep -qE "Scheduler +: Task Scheduler" || { echo "FAIL: not routed to Task Scheduler"; fail=1; }
echo "$win" | grep -q "task 'session-vault flush' daily 11:30"  || { echo "FAIL: flush task missing"; fail=1; }
echo "$win" | grep -q "task 'session-vault bq-sync' daily 12:00" || { echo "FAIL: bq-sync task missing"; fail=1; }
echo "$win" | grep -q "task 'session-vault backup' daily 12:30"  || { echo "FAIL: backup task missing (backup_enabled)"; fail=1; }
echo "$win" | grep -qi 'cron\|launchd\|systemd' && { echo "FAIL: Windows plan mentions a non-Windows scheduler"; fail=1; }
echo "$win" | grep -q 'Dry-run complete' || { echo "FAIL: Windows dry-run did not complete"; fail=1; }

echo "--- Windows: pin step instructs when the bundled python is absent (Linux CI) ---"
echo "$win" | grep -q 'Set logging.cloudsdk_python' || { echo "FAIL: pin step did not instruct when python undetected"; fail=1; }

echo "--- Windows: pin step says 'already pinned' when configured ---"
printf '%s\n' '{ "gcp": {"personal_project":"example-project"}, "logging": {"enabled":true, "cloudsdk_python":"/c/py/python.exe"} }' > "$SCRATCH/pinned.json"
pinned="$(VAULT_OS='MINGW64_NT-10.0' SESSION_VAULT_CONFIG="$SCRATCH/pinned.json" bash "$SV/setup-vault.sh" --dry-run 2>&1)"
echo "$pinned" | grep -q 'already pinned in config: /c/py/python.exe' || { echo "FAIL: configured pin not recognised"; fail=1; }

echo "--- Windows: python3 is the Microsoft Store placeholder (setup must not stop) ---"
REAL_PY="$(command -v python3)"
STUB="$SCRATCH/stub"; mkdir -p "$STUB" "$SCRATCH/home"
mkstub() { printf '#!/bin/sh\necho "Python was not found; run without arguments to install from the Microsoft Store" >&2\nexit 49\n' > "$STUB/$1"; chmod +x "$STUB/$1"; }
mkstub python3
printf '#!/bin/sh\nexec "%s" "$@"\n' "$REAL_PY" > "$STUB/python"; chmod +x "$STUB/python"
stubrun() { PATH="$STUB:$PATH" HOME="$SCRATCH/home" VAULT_OS='MINGW64_NT-10.0' SESSION_VAULT_CONFIG="$SCRATCH/cfg.json" \
  bash "$SV/setup-vault.sh" --dry-run 2>&1; }
out="$(stubrun)"
echo "$out" | grep -q "python3 is not a working Python here; using $STUB/python" \
  || { echo "FAIL: did not fall back to python when python3 is the Store stub"; fail=1; }
echo "$out" | grep -q 'Dry-run complete' || { echo "FAIL: Store-stub dry-run did not complete"; echo "$out" | tail -5; fail=1; }

echo "--- Windows: the vault's own python3 shim from an earlier install wins ---"
mkdir -p "$SCRATCH/home/.claude/session-vault/bin"
printf '#!/bin/sh\nexec "%s" "$@"\n' "$REAL_PY" > "$SCRATCH/home/.claude/session-vault/bin/python3"
chmod +x "$SCRATCH/home/.claude/session-vault/bin/python3"
out="$(stubrun)"
echo "$out" | grep -q 'not a working Python here' && { echo "FAIL: shim present but a temp shim was made"; fail=1; }
echo "$out" | grep -q 'Dry-run complete' || { echo "FAIL: shim dry-run did not complete"; fail=1; }
rm -rf "$SCRATCH/home/.claude"

echo "--- Windows: real Python under a path with a space, a \$ and an apostrophe ---"
ODD="$SCRATCH/Program Files/Cost\$Center/O'Brien"; mkdir -p "$ODD"
printf '#!/bin/sh\nexec "%s" "$@"\n' "$REAL_PY" > "$ODD/python"; chmod +x "$ODD/python"
rm -f "$STUB/python"
out="$(PATH="$STUB:$ODD:$PATH" HOME="$SCRATCH/home" VAULT_OS='MINGW64_NT-10.0' SESSION_VAULT_CONFIG="$SCRATCH/cfg.json" \
  bash "$SV/setup-vault.sh" --dry-run 2>&1)"
echo "$out" | grep -qF "using $ODD/python for this run" || { echo "FAIL: odd-path python not used"; fail=1; }
echo "$out" | grep -q 'Dry-run complete' || { echo "FAIL: odd-path dry-run did not complete"; echo "$out" | tail -3; fail=1; }

echo "--- Windows: python3 and python are placeholders, the py launcher works ---"
mkstub python
# shellcheck disable=SC2016  # the $1 / $@ belong to the written stub, not this shell
printf '#!/bin/sh\n[ "$1" = "-3" ] || exit 9\nshift\nexec "%s" "$@"\n' "$REAL_PY" > "$STUB/py"; chmod +x "$STUB/py"
out="$(stubrun)"
echo "$out" | grep -q "using $STUB/py -3 for this run" || { echo "FAIL: did not fall back to py -3"; fail=1; }
echo "$out" | grep -q 'Dry-run complete' || { echo "FAIL: py -3 dry-run did not complete"; fail=1; }

echo "--- Windows: no real Python at all stops with a clear message ---"
mkstub python; mkstub py
out="$(stubrun)"; rc=$?
[ "$rc" -ne 0 ] || { echo "FAIL: no-python run exited 0"; fail=1; }
echo "$out" | grep -q 'No working Python 3 found' || { echo "FAIL: no clear no-python message"; fail=1; }

echo "--- macOS branch still routes to launchd ---"
mac="$(dry 'Darwin')"
echo "$mac" | grep -qE "Scheduler +: launchd" || { echo "FAIL: macOS not routed to launchd"; fail=1; }

echo "--- Linux branch still routes to cron ---"
lin="$(dry 'Linux')"
echo "$lin" | grep -qE "Scheduler +: cron \+ systemd" || { echo "FAIL: Linux not routed to cron"; fail=1; }

if [ "$fail" -eq 0 ]; then
  echo "PASS: windows setup branch (Task Scheduler render + pin; mac/linux unchanged)"
else
  exit 1
fi
