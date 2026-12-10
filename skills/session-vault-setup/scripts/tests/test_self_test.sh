#!/usr/bin/env bash
# Regression: the install self-test must PASS only when a row driven through the REAL prompt
# hook actually lands, and FAIL LOUDLY when it does not. Runs vault_self_test (lib/vault-selftest.sh)
# against the real bq-log-prompt.sh with a mock `bq`: a "good" mock stores the inserted row and
# counts it back on query; a "broken" mock silently drops the insert (the exact silent-broken
# install this guard exists to catch).
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SV="$(cd "$DIR/.." && pwd)"
fail=0

SCRATCH="$(mktemp -d)"
trap 'rm -rf "$SCRATCH"' EXIT

# Config so bq-log-prompt.sh resolves an enabled vault with a project.
printf '%s\n' '{ "gcp": {"personal_project":"example-project"}, "logging": {"enabled":true, "offset_state_dir":"'"$SCRATCH"'/offsets"} }' > "$SCRATCH/cfg.json"
export SESSION_VAULT_CONFIG="$SCRATCH/cfg.json"
export VAULT_OFFSET_DIR="$SCRATCH/offsets"
# Resolve VAULT_* the way setup does, so the function has its targets.
eval "$(python3 "$SV/_vault.py" --shell-env)"
# Point the isolated gcloud config at a scratch dir with no credentials, so if the mock bq ever
# failed to shadow the real one, a forced live insert would have nothing to authenticate with.
export VAULT_GCLOUD_CONFIG="$SCRATCH/gcloud"
export VAULT_BQ_PROJECT VAULT_MESSAGES_TABLE VAULT_GCLOUD_CONFIG
# Fast: one query, no sleeping, in the tests.
export VAULT_SELFTEST_RETRIES=2 VAULT_SELFTEST_SLEEP=0
export STORE="$SCRATCH/store.ndjson"; : > "$STORE"

# --- mock bq: stores inserts, counts them back on query (a working install) ---
mkdir -p "$SCRATCH/good"
cat > "$SCRATCH/good/bq" <<'EOF'
#!/usr/bin/env bash
mode=""; for a in "$@"; do case "$a" in insert) mode=insert;; query) mode=query;; esac; done
if [ "$mode" = insert ]; then
  cat "${@: -1}" >> "$STORE"; exit 0
elif [ "$mode" = query ]; then
  sql="${@: -1}"
  content=$(printf '%s' "$sql" | sed -n "s/.*content = '\\(.*\\)'.*/\\1/p")
  printf 'f0_\n'
  grep -Fc "\"content\":\"$content\"" "$STORE" 2>/dev/null || echo 0
  exit 0
fi
exit 0
EOF
chmod +x "$SCRATCH/good/bq"

# --- mock bq: drops inserts (a silently-broken install) ---
mkdir -p "$SCRATCH/broken"
cat > "$SCRATCH/broken/bq" <<'EOF'
#!/usr/bin/env bash
mode=""; for a in "$@"; do case "$a" in query) mode=query;; esac; done
if [ "$mode" = query ]; then printf 'f0_\n0\n'; fi
exit 0
EOF
chmod +x "$SCRATCH/broken/bq"

# --- mock bq: drops inserts but runs a REAL content-exact query against STORE. Used to prove a
#     foreign row already in the table cannot be mistaken for ours. ---
mkdir -p "$SCRATCH/dropq"
cat > "$SCRATCH/dropq/bq" <<'EOF'
#!/usr/bin/env bash
mode=""; for a in "$@"; do case "$a" in insert) mode=insert;; query) mode=query;; esac; done
if [ "$mode" = insert ]; then exit 0; fi   # drop the insert
if [ "$mode" = query ]; then
  sql="${@: -1}"
  content=$(printf '%s' "$sql" | sed -n "s/.*content = '\\(.*\\)'.*/\\1/p")
  printf 'f0_\n'
  grep -Fc "\"content\":\"$content\"" "$STORE" 2>/dev/null || echo 0
  exit 0
fi
exit 0
EOF
chmod +x "$SCRATCH/dropq/bq"

# shellcheck source=../lib/vault-selftest.sh
# shellcheck disable=SC1091
. "$SV/lib/vault-selftest.sh"

echo "--- good install: self-test PASSES ---"
: > "$STORE"
if PATH="$SCRATCH/good:$PATH" vault_self_test "$SV/bq-log-prompt.sh" >"$SCRATCH/good.out" 2>&1; then
  grep -q 'SELF-TEST PASS' "$SCRATCH/good.out" || { echo "FAIL: no PASS line on a good install"; cat "$SCRATCH/good.out"; fail=1; }
else
  echo "FAIL: self-test returned non-zero on a working install"; cat "$SCRATCH/good.out"; fail=1
fi

echo "--- broken install: self-test FAILS LOUDLY ---"
: > "$STORE"
if PATH="$SCRATCH/broken:$PATH" vault_self_test "$SV/bq-log-prompt.sh" >"$SCRATCH/broken.out" 2>&1; then
  echo "FAIL: self-test returned zero on a silently-broken install"; cat "$SCRATCH/broken.out"; fail=1
else
  grep -q 'SELF-TEST FAILED' "$SCRATCH/broken.out" || { echo "FAIL: broken install did not print a loud failure"; cat "$SCRATCH/broken.out"; fail=1; }
fi

echo "--- foreign row present + our insert dropped: self-test still FAILS (no cross-run match) ---"
# A different run's row already sits in the store; a broken install must NOT mistake it for ours.
: > "$STORE"
printf '%s\n' '{"session_id":"5e1f7e57-0000-4000-8000-000000000000","content":"session-vault install self-test deadbeefcafe0000deadbeefcafe0000"}' > "$STORE"
if PATH="$SCRATCH/dropq:$PATH" vault_self_test "$SV/bq-log-prompt.sh" >"$SCRATCH/foreign.out" 2>&1; then
  echo "FAIL: self-test passed on a foreign row (cross-run marker match)"; cat "$SCRATCH/foreign.out"; fail=1
else
  grep -q 'SELF-TEST FAILED' "$SCRATCH/foreign.out" || { echo "FAIL: foreign-row case did not fail loudly"; fail=1; }
fi

# --- mock bq: stores prompt inserts, drops Stop-hook (response) inserts ---
mkdir -p "$SCRATCH/noresp"
sed 's#^  cat "${@: -1}" >> "$STORE"; exit 0#  case "${@: -1}" in *session-vault-resp*) exit 0;; esac; cat "${@: -1}" >> "$STORE"; exit 0#' \
  "$SCRATCH/good/bq" > "$SCRATCH/noresp/bq"
chmod +x "$SCRATCH/noresp/bq"

# --- mock bq: an insert fails unless CLOUDSDK_PYTHON is set (a Mac whose default python3 is too
#     old for gcloud). Queries always work, as they do in the setup shell. ---
mkdir -p "$SCRATCH/needpy"
sed 's#^  cat "${@: -1}" >> "$STORE"; exit 0#  [ -n "${CLOUDSDK_PYTHON:-}" ] || exit 1; cat "${@: -1}" >> "$STORE"; exit 0#' \
  "$SCRATCH/good/bq" > "$SCRATCH/needpy/bq"
chmod +x "$SCRATCH/needpy/bq"

echo "--- good install, both hooks: self-test PASSES and names the Stop hook ---"
: > "$STORE"
if PATH="$SCRATCH/good:$PATH" vault_self_test "$SV/bq-log-prompt.sh" "$SV/bq-log-response.sh" >"$SCRATCH/both.out" 2>&1; then
  grep -q 'SELF-TEST PASS.*Stop hook' "$SCRATCH/both.out" || { echo "FAIL: no two-hook PASS line"; cat "$SCRATCH/both.out"; fail=1; }
  grep -q '"role":"assistant"' "$STORE" || { echo "FAIL: no assistant row reached bq"; cat "$STORE"; fail=1; }
else
  echo "FAIL: two-hook self-test returned non-zero on a working install"; cat "$SCRATCH/both.out"; fail=1
fi
ls "$VAULT_OFFSET_DIR"/5e1f7e57-* >/dev/null 2>&1 && { echo "FAIL: sentinel offset not cleaned up"; fail=1; }

echo "--- a leftover offset from an interrupted run cannot false-fail the next run ---"
mkdir -p "$VAULT_OFFSET_DIR"
printf '1' > "$VAULT_OFFSET_DIR/5e1f7e57-0000-4000-8000-000000000000"
: > "$STORE"
if PATH="$SCRATCH/good:$PATH" vault_self_test "$SV/bq-log-prompt.sh" "$SV/bq-log-response.sh" >"$SCRATCH/stale.out" 2>&1; then :; else
  echo "FAIL: a stale sentinel offset made a healthy install fail"; cat "$SCRATCH/stale.out"; fail=1
fi
rm -f "$VAULT_OFFSET_DIR/5e1f7e57-0000-4000-8000-000000000000"

echo "--- Stop hook drops its insert: self-test FAILS and names the Stop hook ---"
: > "$STORE"
if PATH="$SCRATCH/noresp:$PATH" vault_self_test "$SV/bq-log-prompt.sh" "$SV/bq-log-response.sh" >"$SCRATCH/noresp.out" 2>&1; then
  echo "FAIL: self-test passed with a silent Stop hook"; cat "$SCRATCH/noresp.out"; fail=1
else
  grep -q 'Stop hook did NOT land' "$SCRATCH/noresp.out" || { echo "FAIL: Stop-hook failure not named"; cat "$SCRATCH/noresp.out"; fail=1; }
  grep -q 'prompt hook did NOT land' "$SCRATCH/noresp.out" && { echo "FAIL: blamed the working prompt hook"; fail=1; }
fi

echo "--- CLOUDSDK_PYTHON only in the setup shell: self-test FAILS (a real session would log nothing) ---"
: > "$STORE"
if CLOUDSDK_PYTHON=/usr/bin/python3 PATH="$SCRATCH/needpy:$PATH" \
     vault_self_test "$SV/bq-log-prompt.sh" "$SV/bq-log-response.sh" >"$SCRATCH/shellpy.out" 2>&1; then
  echo "FAIL: self-test passed on a shell-only CLOUDSDK_PYTHON"; cat "$SCRATCH/shellpy.out"; fail=1
else
  grep -q 'SELF-TEST FAILED' "$SCRATCH/shellpy.out" || { echo "FAIL: shell-only python did not fail loudly"; fail=1; }
fi

echo "--- CLOUDSDK_PYTHON pinned in the config: self-test PASSES ---"
: > "$STORE"
printf '%s\n' '{ "gcp": {"personal_project":"example-project"}, "logging": {"enabled":true, "offset_state_dir":"'"$SCRATCH"'/offsets", "cloudsdk_python":"/usr/bin/python3"} }' > "$SCRATCH/cfg-pinned.json"
if SESSION_VAULT_CONFIG="$SCRATCH/cfg-pinned.json" PATH="$SCRATCH/needpy:$PATH" \
     vault_self_test "$SV/bq-log-prompt.sh" "$SV/bq-log-response.sh" >"$SCRATCH/pinned.out" 2>&1; then
  grep -q 'SELF-TEST PASS' "$SCRATCH/pinned.out" || { echo "FAIL: pinned python no PASS line"; fail=1; }
else
  echo "FAIL: self-test failed with CLOUDSDK_PYTHON pinned in the config"; cat "$SCRATCH/pinned.out"; fail=1
fi

echo "--- missing Stop hook: self-test FAILS ---"
if PATH="$SCRATCH/good:$PATH" vault_self_test "$SV/bq-log-prompt.sh" "$SV/does-not-exist.sh" >"$SCRATCH/missr.out" 2>&1; then
  echo "FAIL: self-test passed with a missing Stop hook"; fail=1
else
  grep -q 'SELF-TEST FAILED' "$SCRATCH/missr.out" || { echo "FAIL: missing Stop hook did not fail loudly"; fail=1; }
fi

echo "--- missing hook: self-test FAILS ---"
if PATH="$SCRATCH/good:$PATH" vault_self_test "$SV/does-not-exist.sh" >"$SCRATCH/miss.out" 2>&1; then
  echo "FAIL: self-test passed with a missing prompt hook"; fail=1
else
  grep -q 'SELF-TEST FAILED' "$SCRATCH/miss.out" || { echo "FAIL: missing hook did not fail loudly"; fail=1; }
fi

# --- Issue #957 snag 2: bq only on the setup shell's PATH ------------------------------------------
# A sandbox PATH that stands in for the background job's PATH: every tool the hooks use, and NO bq
# or gcloud (a real one on this host must not leak in). The mock bq lives only in $SCRATCH/good,
# which is on the caller's (setup shell's) PATH, like ~/google-cloud-sdk/bin added by .zshrc.
SANDBOX="$SCRATCH/sandbox"
mkdir -p "$SANDBOX"
for t in bash env python3 jq cat date mkdir mktemp rm uname hostname wc tr tail head dirname sleep \
         kill pgrep timeout gtimeout grep sed cut printf ls cp mv basename id; do
  p="$(command -v "$t" 2>/dev/null)" || continue
  case "$p" in /*) ln -s "$p" "$SANDBOX/$t" ;; esac
done
if PATH="$SANDBOX" command -v bq >/dev/null 2>&1; then
  echo "FAIL: the sandbox PATH finds a bq; the test cannot discriminate"; fail=1
fi
printf '%s\n' '{ "gcp": {"personal_project":"example-project"}, "logging": {"enabled":true, "offset_state_dir":"'"$SCRATCH"'/offsets", "cloudsdk_bin":"'"$SCRATCH"'/good"} }' > "$SCRATCH/cfg-sdk.json"

echo "--- bq only on the setup shell's PATH, nothing recorded: self-test FAILS and names the PATH ---"
: > "$STORE"
if VAULT_SELFTEST_PATH="$SANDBOX" PATH="$SCRATCH/good:$PATH" \
     vault_self_test "$SV/bq-log-prompt.sh" "$SV/bq-log-response.sh" >"$SCRATCH/bgpath.out" 2>&1; then
  echo "FAIL: self-test passed although the hooks cannot find bq on the background PATH"; cat "$SCRATCH/bgpath.out"; fail=1
else
  grep -q 'SELF-TEST FAILED' "$SCRATCH/bgpath.out" || { echo "FAIL: background-PATH miss did not fail loudly"; fail=1; }
  grep -qF "$SANDBOX" "$SCRATCH/bgpath.out" || { echo "FAIL: the failure does not name the PATH the hooks ran with"; cat "$SCRATCH/bgpath.out"; fail=1; }
fi
[ -s "$STORE" ] && { echo "FAIL: a hook reached the mock bq through the setup shell's PATH"; cat "$STORE"; fail=1; }

echo "--- same, with logging.cloudsdk_bin recorded: self-test PASSES and both hooks reach bq ---"
: > "$STORE"
if SESSION_VAULT_CONFIG="$SCRATCH/cfg-sdk.json" VAULT_SELFTEST_PATH="$SANDBOX" PATH="$SCRATCH/good:$PATH" \
     vault_self_test "$SV/bq-log-prompt.sh" "$SV/bq-log-response.sh" >"$SCRATCH/sdkpath.out" 2>&1; then
  grep -q '"role":"user"' "$STORE" || { echo "FAIL: the prompt hook did not reach bq"; fail=1; }
  grep -q '"role":"assistant"' "$STORE" || { echo "FAIL: the Stop hook did not reach bq"; fail=1; }
else
  echo "FAIL: self-test failed with the Cloud SDK folder recorded in the config"; cat "$SCRATCH/sdkpath.out"; fail=1
fi

echo "--- setup's own self_test() hands the scheduler PATH to the hooks (wiring) ---"
# The real self_test() from setup-vault.sh, with PATH_VALUE set to the sandbox (it stands in for the
# rendered scheduler PATH) and the real hooks as the install dir.
sed -n '/^self_test() {/,/^}/p' "$SV/setup-vault.sh" > "$SCRATCH/self_test.sh"
grep -q '^self_test() {' "$SCRATCH/self_test.sh" || { echo "FAIL: self_test() not found in setup-vault.sh"; fail=1; }
# shellcheck disable=SC1091
. "$SCRATCH/self_test.sh"
# shellcheck disable=SC2317,SC2329
step(){ :; }
# shellcheck disable=SC2317,SC2329
fail_exit(){ printf 'FAILED: %s\n' "$1"; exit 1; }
# shellcheck disable=SC2034  # read by the sourced self_test()
INSTALL_DIR="$SV" PATH_VALUE="$SANDBOX" DRY_RUN=0 OS_CLASS=linux
: > "$STORE"
if ( PATH="$SCRATCH/good:$PATH" self_test ) >"$SCRATCH/wire-neg.out" 2>&1; then
  echo "FAIL: setup's self_test() passed with bq only on the setup shell's PATH"; cat "$SCRATCH/wire-neg.out"; fail=1
fi
[ -s "$STORE" ] && { echo "FAIL: setup's self_test() let the hooks use the setup shell's PATH"; fail=1; }
: > "$STORE"
if ( SESSION_VAULT_CONFIG="$SCRATCH/cfg-sdk.json" PATH="$SCRATCH/good:$PATH" self_test ) >"$SCRATCH/wire-pos.out" 2>&1; then
  grep -q '"role":"assistant"' "$STORE" || { echo "FAIL: wiring PASS without a Stop-hook insert"; fail=1; }
else
  echo "FAIL: setup's self_test() failed with the SDK folder recorded"; cat "$SCRATCH/wire-pos.out"; fail=1
fi
# On Windows self_test() runs the hooks with the bare PATH Claude Code gives them (/usr/bin:/bin):
# test_win_preamble.sh checks that wiring. It is not run here, because what /usr/bin holds differs
# from host to host.

if [ "$fail" -eq 0 ]; then
  echo "PASS: install self-test (passes on a real landing, fails loudly on a silent drop)"
else
  exit 1
fi
