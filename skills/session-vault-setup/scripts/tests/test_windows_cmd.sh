#!/usr/bin/env bash
# Regression for the Windows .cmd / schtasks render quoting (lib/win-schtasks.sh). Windows paths
# carry spaces ("Program Files (x86)"), apostrophes ("O'Brien"), and & ("R&D"); each must survive
# both bash (the -lc payload) and cmd.exe (the batch `set` + /TR). bash quoting is identical across
# platforms, so the -lc payload is validated FUNCTIONALLY by running it here; the cmd.exe pieces are
# checked structurally.
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SV="$(cd "$DIR/.." && pwd)"
fail=0

# shellcheck source=../lib/win-schtasks.sh
# shellcheck disable=SC1091
. "$SV/lib/win-schtasks.sh"

echo "--- bash payload survives spaces + apostrophe (functional: run it) ---"
awk_dir="/c/Users/you/O'Brien/Program Files (x86)/bin"
payload="$(vault_win_bash_payload "$awk_dir:/usr/bin" ':')"   # RUN_CMD ':' is a no-op
# Run the payload in a real bash and print the resulting PATH; the escaping must not break parsing.
# stderr goes to a per-run temp file: a fixed /tmp path fails on a shared machine when another
# user already owns it.
err="$(mktemp)"
trap 'rm -f "$err"' EXIT
got="$(bash -lc "$payload"'; printf %s "$PATH"' 2>"$err" || true)"
if [ -s "$err" ]; then echo "FAIL: payload did not parse: $(cat "$err")"; fail=1; fi
case "$got" in
  *"/c/Users/you/O'Brien/Program Files (x86)/bin"*) : ;;
  *) echo "FAIL: escaped dir missing from PATH; got: $got"; fail=1 ;;
esac

echo "--- run_cmd script path with an apostrophe stays intact ---"
run_cmd="python3 $(vault_sq "/c/Users/you/O'Brien/x.py")"
p2="$(vault_win_bash_payload "/usr/bin" "$run_cmd")"
# Replace python3 with a probe that echoes its arg, then run the payload; the path must round-trip.
probe="$(printf '%s' "$p2" | sed "s#python3 #printf '%s\\\\n' #")"
got2="$(bash -lc "$probe" 2>/dev/null | tail -n1 || true)"
[ "$got2" = "/c/Users/you/O'Brien/x.py" ] || { echo "FAIL: script path mangled; got: $got2"; fail=1; }

echo "--- .cmd body uses set \"VAR=VAL\" (protects & | < >) ---"
body="$(vault_win_cmd_body 'C:\Git\bin\bash.exe' '/c/vault gcloud' 'C:/Tools/R&D/python.exe' 'export PATH=x; :')"
printf '%s' "$body" | grep -q 'set "CLOUDSDK_CONFIG=/c/vault gcloud"' || { echo "FAIL: CLOUDSDK_CONFIG not set-quoted"; fail=1; }
printf '%s' "$body" | grep -q 'set "CLOUDSDK_PYTHON=C:/Tools/R&D/python.exe"' || { echo "FAIL: CLOUDSDK_PYTHON not set-quoted (& unprotected)"; fail=1; }
# The bare (unquoted) form would leave the value ending before & - guard against a regression to it.
printf '%s' "$body" | grep -q 'set CLOUDSDK_PYTHON=C:/Tools/R&D' && { echo "FAIL: unquoted set form present"; fail=1; }

echo "--- .cmd body sets PYTHONUTF8=1 (scheduled python reads files as cp1252 otherwise) ---"
printf '%s' "$body" | grep -q 'set "PYTHONUTF8=1"' || { echo "FAIL: PYTHONUTF8=1 not set"; fail=1; }

echo "--- CLOUDSDK_PYTHON line omitted when empty ---"
body2="$(vault_win_cmd_body 'C:\Git\bin\bash.exe' '/c/cfg' '' 'x')"
printf '%s' "$body2" | grep -q 'CLOUDSDK_PYTHON' && { echo "FAIL: empty CLOUDSDK_PYTHON should be omitted"; fail=1; }

echo "--- /TR value is double-quoted (path with a space cannot split) ---"
tr="$(vault_win_tr_arg '/c/Users/you/Alex Smith/.claude/session-vault/tasks/flush.cmd')"
[ "$tr" = '"/c/Users/you/Alex Smith/.claude/session-vault/tasks/flush.cmd"' ] || { echo "FAIL: /TR not double-quoted; got: $tr"; fail=1; }

if [ "$fail" -eq 0 ]; then
  echo "PASS: windows cmd/schtasks render (spaces, apostrophes, & all safe)"
else
  exit 1
fi
