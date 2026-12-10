#!/usr/bin/env bash
# Regression for issue #957 snag 2: setup must find the Cloud SDK and record its folder as
# logging.cloudsdk_bin, so the hooks and background jobs find gcloud/bq even when only the user's
# terminal profile puts the SDK on PATH (~/google-cloud-sdk/bin from .zshrc). Checks setup's real
# entry points: the dry-run plan (no write), the Windows branch (saved there too: Claude Code starts
# the hooks with a bare PATH), and the real
# record_cloudsdk_bin() (writes once, leaves an unchanged value alone, replaces a stale one).
set -uo pipefail

SV="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
fail=0
SCRATCH="$(mktemp -d)"
trap 'rm -rf "$SCRATCH"' EXIT

# Mock Cloud SDK folders: every gcloud/bq call just succeeds (the dry run makes no cloud calls that
# need more). SDK holds both tools; GC and BQ split them, as a hand-made link can.
mkdir -p "$SCRATCH/sdk" "$SCRATCH/gc" "$SCRATCH/bqonly"
for f in "$SCRATCH/sdk/gcloud" "$SCRATCH/sdk/bq" "$SCRATCH/gc/gcloud" "$SCRATCH/bqonly/bq"; do
  printf '#!/usr/bin/env bash\nexit 0\n' > "$f"; chmod +x "$f"
done
printf '%s\n' '{ "gcp": {"personal_project":"example-project"}, "logging": {"enabled":true} }' > "$SCRATCH/cfg.json"
cfg_value() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("logging",{}).get("cloudsdk_bin",""))' "$1"; }

echo "--- macOS dry run: plans to save the SDK folder, writes nothing ---"
before="$(cat "$SCRATCH/cfg.json")"
out="$(env -u CLOUDSDK_PYTHON VAULT_OS=Darwin SESSION_VAULT_CONFIG="$SCRATCH/cfg.json" PATH="$SCRATCH/sdk:$PATH" \
        bash "$SV/setup-vault.sh" --dry-run 2>&1)"; rc=$?
[ "$rc" -eq 0 ] || { echo "FAIL: dry run exited $rc"; echo "$out"; fail=1; }
echo "$out" | grep -qF "would save logging.cloudsdk_bin=$SCRATCH/sdk" \
  || { echo "FAIL: dry run does not plan logging.cloudsdk_bin=$SCRATCH/sdk"; echo "$out"; fail=1; }
[ "$(cat "$SCRATCH/cfg.json")" = "$before" ] || { echo "FAIL: dry run changed the config"; fail=1; }
[ -e "$SCRATCH/cfg.json.bak" ] && { echo "FAIL: dry run wrote a .bak"; fail=1; }

echo "--- Windows dry run: plans the cloudsdk_bin step too (Claude Code gives hooks a bare PATH) ---"
out="$(env -u CLOUDSDK_PYTHON VAULT_OS='MINGW64_NT-10.0' SESSION_VAULT_CONFIG="$SCRATCH/cfg.json" PATH="$SCRATCH/sdk:$PATH" \
        bash "$SV/setup-vault.sh" --dry-run 2>&1)"
echo "$out" | grep -q "would save logging.cloudsdk_bin=$SCRATCH/sdk" || { echo "FAIL: the Windows plan skips cloudsdk_bin"; echo "$out"; fail=1; }
echo "$out" | grep -q 'Dry-run complete' || { echo "FAIL: Windows dry run did not complete"; echo "$out"; fail=1; }

# The real record_cloudsdk_bin() and its read-back helper, cut out of setup-vault.sh.
FNS="$SCRATCH/fns.sh"
for fn in vault_cloudsdk_bin record_cloudsdk_bin; do
  sed -n "/^${fn}() {/,/^}/p" "$SV/setup-vault.sh" >> "$FNS"
  grep -q "^${fn}() {" "$FNS" || { echo "FAIL: ${fn} not found in setup-vault.sh"; exit 1; }
done
# shellcheck disable=SC1090
. "$FNS"
# shellcheck disable=SC2317,SC2329
step(){ :; }
# shellcheck disable=SC2317,SC2329
log(){ printf '%s\n' "$*"; }
# shellcheck disable=SC2317,SC2329
fail_exit(){ printf 'FAILED: %s\n' "$1"; exit 1; }
# shellcheck disable=SC2034  # read by the sourced functions
DIR="$SV" DRY_RUN=0 OS_CLASS=macos
export SESSION_VAULT_CONFIG="$SCRATCH/real.json"

echo "--- real run: saves the folder holding gcloud and bq, with a .bak ---"
printf '%s\n' '{ "gcp": {"personal_project":"example-project"}, "logging": {"enabled":true} }' > "$SESSION_VAULT_CONFIG"
( PATH="$SCRATCH/sdk:$PATH" record_cloudsdk_bin ) >"$SCRATCH/rec1.out" 2>&1 || { echo "FAIL: record failed"; cat "$SCRATCH/rec1.out"; fail=1; }
[ "$(cfg_value "$SESSION_VAULT_CONFIG")" = "$SCRATCH/sdk" ] || { echo "FAIL: saved '$(cfg_value "$SESSION_VAULT_CONFIG")', want $SCRATCH/sdk"; fail=1; }
[ -f "$SESSION_VAULT_CONFIG.bak" ] || { echo "FAIL: no .bak on the first write"; fail=1; }
python3 -c 'import json,sys; c=json.load(open(sys.argv[1])); assert c["logging"]["enabled"] is True and c["gcp"]["personal_project"]=="example-project"' "$SESSION_VAULT_CONFIG" \
  || { echo "FAIL: other config values were not kept"; fail=1; }

echo "--- real run again, same folder: the config is not rewritten (no new .bak) ---"
rm -f "$SESSION_VAULT_CONFIG.bak"
same="$(cat "$SESSION_VAULT_CONFIG")"
( PATH="$SCRATCH/sdk:$PATH" record_cloudsdk_bin ) >"$SCRATCH/rec2.out" 2>&1 || { echo "FAIL: second record failed"; cat "$SCRATCH/rec2.out"; fail=1; }
[ -e "$SESSION_VAULT_CONFIG.bak" ] && { echo "FAIL: an unchanged value rewrote the config"; fail=1; }
[ "$(cat "$SESSION_VAULT_CONFIG")" = "$same" ] || { echo "FAIL: the config bytes changed"; fail=1; }

echo "--- the SDK moved: the stale value is replaced, with a .bak ---"
printf '%s\n' '{ "gcp": {"personal_project":"example-project"}, "logging": {"enabled":true, "cloudsdk_bin":"/old/sdk/bin"} }' > "$SESSION_VAULT_CONFIG"
rm -f "$SESSION_VAULT_CONFIG.bak"
( PATH="$SCRATCH/sdk:$PATH" record_cloudsdk_bin ) >"$SCRATCH/rec3.out" 2>&1 || { echo "FAIL: stale record failed"; cat "$SCRATCH/rec3.out"; fail=1; }
[ "$(cfg_value "$SESSION_VAULT_CONFIG")" = "$SCRATCH/sdk" ] || { echo "FAIL: stale value not replaced"; fail=1; }
grep -q '/old/sdk/bin' "$SESSION_VAULT_CONFIG.bak" 2>/dev/null || { echo "FAIL: the .bak does not hold the old value"; fail=1; }

echo "--- gcloud and bq in different folders: both are saved ---"
printf '%s\n' '{ "logging": {"enabled":true} }' > "$SESSION_VAULT_CONFIG"
( PATH="$SCRATCH/gc:$SCRATCH/bqonly:$PATH" record_cloudsdk_bin ) >"$SCRATCH/rec4.out" 2>&1 || { echo "FAIL: split record failed"; cat "$SCRATCH/rec4.out"; fail=1; }
[ "$(cfg_value "$SESSION_VAULT_CONFIG")" = "$SCRATCH/gc:$SCRATCH/bqonly" ] || { echo "FAIL: saved '$(cfg_value "$SESSION_VAULT_CONFIG")', want both folders"; fail=1; }

echo "--- Windows: record_cloudsdk_bin saves the SDK folder too ---"
printf '%s\n' '{ "logging": {"enabled":true} }' > "$SESSION_VAULT_CONFIG"
# shellcheck disable=SC2030,SC2034  # OS_CLASS is read by the sourced record_cloudsdk_bin()
( OS_CLASS=windows; PATH="$SCRATCH/sdk:$PATH" record_cloudsdk_bin ) >/dev/null 2>&1
[ "$(cfg_value "$SESSION_VAULT_CONFIG")" = "$SCRATCH/sdk" ] || { echo "FAIL: Windows did not save cloudsdk_bin"; fail=1; }

echo "--- Windows: a jq.exe that ends its output with CRLF still reads the save back ---"
mkdir -p "$SCRATCH/crlf"
printf '#!/usr/bin/env bash\n%s "$@" | sed "s/\\$/\\r/"\n' "$(command -v jq)" > "$SCRATCH/crlf/jq"
chmod +x "$SCRATCH/crlf/jq"
printf '%s\n' '{ "logging": {"enabled":true} }' > "$SESSION_VAULT_CONFIG"
# shellcheck disable=SC2030,SC2031,SC2034
( OS_CLASS=windows; PATH="$SCRATCH/crlf:$SCRATCH/sdk:$PATH" record_cloudsdk_bin ) >"$SCRATCH/rec6.out" 2>&1 \
  || { echo "FAIL: Windows stopped on a saved value read back with CRLF"; cat "$SCRATCH/rec6.out"; fail=1; }

echo "--- Windows: a save that fails stops setup (the hooks find bq only through it there) ---"
mkdir -p "$SCRATCH/cfgdir"
# shellcheck disable=SC2030,SC2031,SC2034
( OS_CLASS=windows; SESSION_VAULT_CONFIG="$SCRATCH/cfgdir"; PATH="$SCRATCH/sdk:$PATH" record_cloudsdk_bin ) >"$SCRATCH/rec5.out" 2>&1 \
  && { echo "FAIL: Windows went on after cloudsdk_bin was not saved"; cat "$SCRATCH/rec5.out"; fail=1; }
grep -q 'FAILED: save logging.cloudsdk_bin' "$SCRATCH/rec5.out" || { echo "FAIL: no clear stop message"; cat "$SCRATCH/rec5.out"; fail=1; }

if [ "$fail" -eq 0 ]; then
  echo "PASS: cloudsdk_bin (setup records the SDK folder on every OS, only when it changed; never on a dry run)"
else
  exit 1
fi
