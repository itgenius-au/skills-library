#!/usr/bin/env bash
# Regression for issue #957 snag 1: a service account that setup has just created can be "not found"
# by IAM for a minute or two, so the first run failed at the BigQuery IAM step. grant_bq_iam must
# retry each IAM call on its own, bounded and with backoff: any error when THIS run created the SA,
# and a "does not exist" error on a re-run (the SA exists but IAM cannot see it yet). Any other error
# on an existing SA must still fail at once. The real functions are cut out of setup-vault.sh (as
# test_install_scripts.sh does) and run against a mock gcloud and bq; `sleep` is replaced so the test
# records the waits and never waits.
set -uo pipefail

SV="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
fail=0
SCRATCH="$(mktemp -d)"
trap 'rm -rf "$SCRATCH"' EXIT

FNS="$SCRATCH/fns.sh"
for fn in ensure_sa retry_iam grant_bq_iam _grant_job_user _grant_dataset_editor; do
  sed -n "/^${fn}() {/,/^}/p" "$SV/setup-vault.sh" >> "$FNS"
done
for fn in ensure_sa retry_iam grant_bq_iam; do
  grep -q "^${fn}() {" "$FNS" || { echo "FAIL: ${fn} not found in setup-vault.sh"; exit 1; }
done
# shellcheck disable=SC1090
. "$FNS"

# Stubs the sourced functions call (shellcheck cannot see the calls).
# shellcheck disable=SC2317,SC2329
step(){ :; }
# shellcheck disable=SC2317,SC2329
log(){ printf '%s\n' "$*"; }
# shellcheck disable=SC2317,SC2329
fail_exit(){ printf 'FAILED: %s\n' "$1"; exit 1; }
# shellcheck disable=SC2317,SC2329
sleep(){ printf '%s\n' "$1" >> "$WAITS"; }

# Read by the sourced functions (shellcheck cannot see that).
# shellcheck disable=SC2034
DIR="$SV"
# shellcheck disable=SC2034
PROJECT="example-project"
# shellcheck disable=SC2034
DATASET="claude_memory_vault"
# shellcheck disable=SC2034
DRY_RUN=0
# shellcheck disable=SC2034
SA_NAME="local-session-sync"
# shellcheck disable=SC2034
SA_EMAIL="local-session-sync@example-project.iam.gserviceaccount.com"
export CALLS="$SCRATCH/calls" WAITS="$SCRATCH/waits" GCLOUD_FAILS="$SCRATCH/gcloud-fails" BQ_FAILS="$SCRATCH/bq-fails" SHOW_FAILS="$SCRATCH/show-fails"

mkdir -p "$SCRATCH/bin"
# gcloud: `describe` exits DESCRIBE_RC; `create` works; the project binding fails while GCLOUD_FAILS > 0,
# with GCLOUD_ERR as the error text (default: the "does not exist" text the builder saw).
cat > "$SCRATCH/bin/gcloud" <<'EOF'
#!/usr/bin/env bash
printf 'gcloud %s\n' "$*" >> "$CALLS"
case "$*" in
  *"service-accounts describe"*) exit "${DESCRIBE_RC:-0}" ;;
  *"service-accounts create"*) exit 0 ;;
  *"add-iam-policy-binding"*)
    n=$(cat "$GCLOUD_FAILS" 2>/dev/null || echo 0)
    if [ "$n" -gt 0 ]; then
      echo $((n - 1)) > "$GCLOUD_FAILS"
      echo "${GCLOUD_ERR:-ERROR: (gcloud.projects.add-iam-policy-binding) INVALID_ARGUMENT: Service account local-session-sync@example-project.iam.gserviceaccount.com does not exist.}" >&2
      exit 1
    fi
    printf '%s\n' 'bindings: []' ;;
esac
exit 0
EOF
# bq: `show` returns the dataset; `update` fails while BQ_FAILS > 0 and prints its error on STDOUT
# (bq can do that); a good update records the ACL it was given.
cat > "$SCRATCH/bin/bq" <<'EOF'
#!/usr/bin/env bash
printf 'bq %s\n' "$*" >> "$CALLS"
case " $* " in
  *" show "*)
    n=$(cat "$SHOW_FAILS" 2>/dev/null || echo 0)
    if [ "$n" -gt 0 ]; then
      echo $((n - 1)) > "$SHOW_FAILS"
      echo "BigQuery error in show operation: Request had invalid authentication credentials."
      exit 1
    fi
    printf '%s\n' '{"access":[{"role":"OWNER","specialGroup":"projectOwners"}],"etag":"e1"}' ;;
  *" update "*)
    n=$(cat "$BQ_FAILS" 2>/dev/null || echo 0)
    if [ "$n" -gt 0 ]; then
      echo $((n - 1)) > "$BQ_FAILS"
      echo "BigQuery error in update operation: IAM setPolicy failed for Dataset example-project:claude_memory_vault: Service account local-session-sync@example-project.iam.gserviceaccount.com does not exist."
      exit 1
    fi
    prev=""
    for a in "$@"; do [ "$prev" = "--source" ] && cp "$a" "$CALLS.acl"; prev="$a"; done
    echo "Dataset 'example-project:claude_memory_vault' successfully updated." ;;
esac
exit 0
EOF
chmod +x "$SCRATCH/bin/gcloud" "$SCRATCH/bin/bq"
PATH="$SCRATCH/bin:$PATH"

reset() { : > "$CALLS"; : > "$WAITS"; echo "$1" > "$GCLOUD_FAILS"; echo "$2" > "$BQ_FAILS"; echo 0 > "$SHOW_FAILS"; rm -f "$CALLS.acl"; }
waits() { tr '\n' ' ' < "$WAITS"; }
tries() { grep -c "$1" "$CALLS"; }

echo "--- ensure_sa sets SA_CREATED=1 only when it creates the SA ---"
reset 0 0
SA_CREATED=0
DESCRIBE_RC=1 ensure_sa >/dev/null 2>&1
[ "$SA_CREATED" = 1 ] || { echo "FAIL: a created SA did not set SA_CREATED=1"; fail=1; }
SA_CREATED=0
DESCRIBE_RC=0 ensure_sa >/dev/null 2>&1
[ "$SA_CREATED" = 0 ] || { echo "FAIL: an existing SA set SA_CREATED=1"; fail=1; }

echo "--- new SA, binding fails twice then works: 3 tries, waits 5 10, granted ---"
reset 2 0
SA_CREATED=1
out="$( grant_bq_iam 2>&1 )"; rc=$?
[ "$rc" -eq 0 ] || { echo "FAIL: grant failed (rc=$rc)"; echo "$out"; fail=1; }
[ "$(tries add-iam-policy-binding)" -eq 3 ] || { echo "FAIL: binding not tried 3 times"; cat "$CALLS"; fail=1; }
[ "$(waits)" = "5 10 " ] || { echo "FAIL: waits were '$(waits)', want '5 10 '"; fail=1; }
grep -q '"userByEmail": "local-session-sync@example-project.iam.gserviceaccount.com"' "$CALLS.acl" 2>/dev/null \
  || { echo "FAIL: dataset ACL not applied with the SA as WRITER"; fail=1; }
echo "$out" | grep -q 'granted bigquery.jobUser' || { echo "FAIL: no granted line"; echo "$out"; fail=1; }
echo "$out" | grep -q 'does not exist' || { echo "FAIL: the IAM error was hidden from the user"; echo "$out"; fail=1; }

echo "--- new SA, an error with other wording (not 'does not exist'): still retried ---"
reset 1 0
SA_CREATED=1
out="$( GCLOUD_ERR='ERROR: (gcloud.projects.add-iam-policy-binding) INVALID_ARGUMENT: Invalid service account (local-session-sync@example-project.iam.gserviceaccount.com).' grant_bq_iam 2>&1 )"; rc=$?
[ "$rc" -eq 0 ] || { echo "FAIL: a new SA's first error was not retried (rc=$rc)"; echo "$out"; fail=1; }
[ "$(tries add-iam-policy-binding)" -eq 2 ] || { echo "FAIL: want 2 binding tries for a new SA"; cat "$CALLS"; fail=1; }

echo "--- new SA, dataset ACL update fails once: retried alone, dataset re-read first ---"
reset 0 1
SA_CREATED=1
out="$( grant_bq_iam 2>&1 )"; rc=$?
[ "$rc" -eq 0 ] || { echo "FAIL: ACL retry did not recover (rc=$rc)"; echo "$out"; fail=1; }
[ "$(tries ' show ')" -eq 2 ] || { echo "FAIL: dataset not re-read on the retry"; cat "$CALLS"; fail=1; }
[ "$(tries ' update ')" -eq 2 ] || { echo "FAIL: ACL update not retried"; cat "$CALLS"; fail=1; }
[ "$(tries add-iam-policy-binding)" -eq 1 ] || { echo "FAIL: the ACL retry re-ran the project binding"; fail=1; }

echo "--- new SA that never appears: 6 tries, waits 5 10 20 40 60, then a clear failure ---"
reset 99 0
SA_CREATED=1
out="$( grant_bq_iam 2>&1 )"; rc=$?
[ "$rc" -ne 0 ] || { echo "FAIL: grant passed with an SA that never appears"; fail=1; }
[ "$(tries add-iam-policy-binding)" -eq 6 ] || { echo "FAIL: not bounded at 6 tries"; cat "$CALLS"; fail=1; }
[ "$(waits)" = "5 10 20 40 60 " ] || { echo "FAIL: backoff was '$(waits)'"; fail=1; }
echo "$out" | grep -q 'FAILED: grant bigquery.jobUser' || { echo "FAIL: no clear failure line"; echo "$out"; fail=1; }

echo "--- re-run, SA exists, IAM still says it does not exist: retried ---"
reset 1 0
SA_CREATED=0
out="$( grant_bq_iam 2>&1 )"; rc=$?
[ "$rc" -eq 0 ] || { echo "FAIL: a not-yet-visible SA on a re-run was not retried (rc=$rc)"; echo "$out"; fail=1; }
[ "$(tries add-iam-policy-binding)" -eq 2 ] || { echo "FAIL: want 2 binding tries"; cat "$CALLS"; fail=1; }
[ "$(waits)" = "5 " ] || { echo "FAIL: waits were '$(waits)', want '5 '"; fail=1; }

echo "--- re-run, SA exists, the ACL error (on stdout) says it does not exist: retried ---"
reset 0 1
SA_CREATED=0
out="$( grant_bq_iam 2>&1 )"; rc=$?
[ "$rc" -eq 0 ] || { echo "FAIL: an ACL 'does not exist' error on stdout was not retried (rc=$rc)"; echo "$out"; fail=1; }
[ "$(tries ' update ')" -eq 2 ] || { echo "FAIL: ACL update not retried"; cat "$CALLS"; fail=1; }

echo "--- SA exists, any other error: one try, no wait, the error is shown ---"
reset 1 0
SA_CREATED=0
out="$( GCLOUD_ERR='ERROR: (gcloud.projects.add-iam-policy-binding) PERMISSION_DENIED: Policy update access denied.' grant_bq_iam 2>&1 )"; rc=$?
[ "$rc" -ne 0 ] || { echo "FAIL: a permission error was retried into a pass"; fail=1; }
[ "$(tries add-iam-policy-binding)" -eq 1 ] || { echo "FAIL: a permission error on an existing SA was retried"; cat "$CALLS"; fail=1; }
[ -s "$WAITS" ] && { echo "FAIL: a permission error waited"; fail=1; }
echo "$out" | grep -q 'PERMISSION_DENIED' || { echo "FAIL: the real error was not shown"; echo "$out"; fail=1; }

echo "--- the dataset read fails once: its error (printed on stdout) is shown, then retried ---"
reset 0 0
echo 1 > "$SHOW_FAILS"
SA_CREATED=1
out="$( grant_bq_iam 2>&1 )"; rc=$?
[ "$rc" -eq 0 ] || { echo "FAIL: a failed dataset read was not retried (rc=$rc)"; echo "$out"; fail=1; }
echo "$out" | grep -q 'BigQuery error in show operation' || { echo "FAIL: the dataset read error was hidden"; echo "$out"; fail=1; }

echo "--- the limits are fixed: an inherited VAULT_IAM_TRIES or VAULT_IAM_WAIT changes nothing ---"
reset 99 0
SA_CREATED=1
out="$( VAULT_IAM_TRIES=50 VAULT_IAM_WAIT=3600 grant_bq_iam 2>&1 )"; rc=$?
[ "$rc" -ne 0 ] || { echo "FAIL: passed with an SA that never appears"; fail=1; }
[ "$(tries add-iam-policy-binding)" -eq 6 ] || { echo "FAIL: VAULT_IAM_TRIES changed the bound"; fail=1; }
[ "$(waits)" = "5 10 20 40 60 " ] || { echo "FAIL: VAULT_IAM_WAIT changed the waits to '$(waits)'"; fail=1; }

if [ "$fail" -eq 0 ]; then
  echo "PASS: IAM retry (a just-created or not-yet-visible SA is retried with backoff; other errors fail at once)"
else
  exit 1
fi
