#!/usr/bin/env bash
# harness-vm.sh: run a test harness on a disposable GCE spot VM, read its result from the serial log,
# then delete the VM and confirm it is gone. No SSH, firewall rule or key is needed.
#
# Usage: harness-vm.sh --harness <file> [--bundle <file>] [--project <id>] [--zone <zone>]
#                      [--machine-type <type>] [--minutes <n>] [--out <file>]
#   --harness       the startup script. Print one `PASS <name>` or `FAIL <name>` line per check, and last
#                   `DONE pass=<n> fail=<m>` as a line of its own.
#   --bundle        a file to upload base64-encoded under the metadata key `bundle`. The harness reads it:
#                   curl -s -H 'Metadata-Flavor: Google' \
#                     http://metadata.google.internal/computeMetadata/v1/instance/attributes/bundle | base64 -d
#   --project       default: gcp.personal_project in ~/.claude/dev-quick-build.config.json (or $DEV_QUICK_BUILD_CONFIG)
#   --zone          default: us-central1-a
#   --machine-type  default: e2-standard-4. Size it for the guards of the code under test.
#   --minutes       how long to wait for the DONE line, 0 to 110 (default 40). 0 reads the log once.
#   --out           where to save the serial log (default: a new temp file, whose path is printed)
#
# The serial port keeps only its latest output, so a long harness can lose early lines from the saved log. The
# script keeps and prints each FAIL line it reads.
#
# The VM is named harness-<UTC time>-<pid>-<random>, never by the caller, so cleanup can only ever delete a VM
# this run created. It is spot, with a 2 h limit and DELETE as its termination action, so it deletes itself even if this
# script is killed. It has no external IP and no service account. Run this with an identity that can create
# VMs in that project; set CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT for it if yours cannot.
#
# Exit: 0 DONE with fail=0; 1 DONE with fail>0; 2 bad arguments or the create failed; 3 no DONE line (the
# limit passed, or the VM was preempted: run it again); 4 the VM is not confirmed gone, whatever the harness
# said. After "the create failed", exit 4 can mean that no VM exists: an identity that cannot create VMs often
# cannot read them either. Env for tests: HARNESS_VM_POLL_SECONDS (default 30).
set -uo pipefail

MAX_VALUE=262144    # 256 KiB, the limit on one metadata value. Two values cannot pass the 512 KiB total.
ZONE=us-central1-a
TYPE=e2-standard-4
MINUTES=40
HARNESS="" BUNDLE="" PROJECT="" OUT=""
POLL="${HARNESS_VM_POLL_SECONDS:-30}"
ATTEMPTED=0
WORK=""
SLEEP_PID=""

die() { echo "harness-vm: $*" >&2; exit 2; }
need() { [ "$1" -ge 2 ] || die "$2 needs a value"; }

while [ $# -gt 0 ]; do
  case "$1" in
    --harness) need $# "$1"; HARNESS=$2; shift 2 ;;
    --bundle) need $# "$1"; BUNDLE=$2; shift 2 ;;
    --project) need $# "$1"; PROJECT=$2; shift 2 ;;
    --zone) need $# "$1"; ZONE=$2; shift 2 ;;
    --machine-type) need $# "$1"; TYPE=$2; shift 2 ;;
    --minutes) need $# "$1"; MINUTES=$2; shift 2 ;;
    --out) need $# "$1"; OUT=$2; shift 2 ;;
    *) die "unknown argument: $1" ;;
  esac
done

if [ -z "$HARNESS" ] || [ ! -s "$HARNESS" ]; then
  die "--harness needs a file with content: ${HARNESS:-none given}"
fi
[ -z "$BUNDLE" ] || [ -s "$BUNDLE" ] || die "--bundle needs a file with content: $BUNDLE"
if ! [[ "$MINUTES" =~ ^[0-9]{1,3}$ ]] || [ "$MINUTES" -gt 110 ]; then
  die "--minutes must be 0 to 110, under the VM's own 2 h limit: $MINUTES"
fi
NAME="harness-$(date -u +%Y%m%d-%H%M%S)-$$-$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')"
if [ -z "$PROJECT" ]; then
  CFG_PATH="${DEV_QUICK_BUILD_CONFIG:-$HOME/.claude/dev-quick-build.config.json}"
  PROJECT=$(python3 -c '
import json, sys
from pathlib import Path
p = Path(sys.argv[1])
if not p.is_file():
    sys.exit(1)
data = json.loads(p.read_text(encoding="utf-8"))
value = (data.get("gcp") or {}).get("personal_project") if isinstance(data, dict) else None
if not isinstance(value, str):
    sys.exit(1)
v = value.strip()
if not v or v in ("your_gcp_project", "<your_gcp_project>", "agent-yourname"):
    sys.exit(1)
print(v)
' "$CFG_PATH" 2>/dev/null) || PROJECT=""
fi
[ -n "$PROJECT" ] || die "--project is required: pass --project <id> or set gcp.personal_project in ~/.claude/dev-quick-build.config.json (see templates/dev-quick-build.config.example.json)"

WORK=$(mktemp -d) || die "cannot create a temp folder"

vm_state() {  # prints exists, gone or unknown. Only a "not found" that names this VM reads as gone.
  local err
  if err=$(gcloud compute instances describe "$NAME" --project="$PROJECT" --zone="$ZONE" --format='value(name)' --quiet 2>&1 >/dev/null); then
    echo exists
  elif [[ "$err" == *"/instances/$NAME"*"was not found"* ]]; then
    echo gone
  else
    echo unknown
  fi
}

# shellcheck disable=SC2317,SC2329  # called from the EXIT trap
cleanup() {
  local rc=$? state
  trap - EXIT INT TERM
  if [ -n "$SLEEP_PID" ]; then
    kill "$SLEEP_PID" 2>/dev/null
  fi
  if [ "$ATTEMPTED" = 1 ]; then
    state=$(vm_state)
    if [ "$state" != gone ]; then
      gcloud compute instances delete "$NAME" --project="$PROJECT" --zone="$ZONE" --quiet >/dev/null
      state=$(vm_state)
    fi
    if [ "$state" = gone ]; then
      echo "VM-GONE"
    else
      echo "VM-NOT-CONFIRMED-GONE $NAME (project $PROJECT, zone $ZONE): if it exists, it deletes itself within 2 h; delete it by hand if you can"
      rc=4
    fi
  fi
  rm -rf "$WORK"
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

# Fixed names in a temp folder: a comma or space in the caller's path would break --metadata-from-file.
cp "$HARNESS" "$WORK/harness" || die "cannot read --harness: $HARNESS"
HARNESS_SIZE=$(wc -c < "$WORK/harness")
[ "$HARNESS_SIZE" -le "$MAX_VALUE" ] || die "--harness is $HARNESS_SIZE bytes, over the 256 KiB limit on a metadata value"
METADATA="startup-script=$WORK/harness"
if [ -n "$BUNDLE" ]; then
  base64 < "$BUNDLE" | tr -d '\n' > "$WORK/bundle" || die "cannot read --bundle: $BUNDLE"
  BUNDLE_SIZE=$(wc -c < "$WORK/bundle")
  [ "$BUNDLE_SIZE" -le "$MAX_VALUE" ] || die "--bundle is $BUNDLE_SIZE bytes once encoded, over the 256 KiB limit on a metadata value"
  METADATA="$METADATA,bundle=$WORK/bundle"
fi
if [ -z "$OUT" ]; then
  OUT=$(mktemp "${TMPDIR:-/tmp}/harness-vm-serial.XXXXXX") || die "cannot create a temp file for the serial log"
fi
# Before the create: an --out that cannot be written must not cost a VM, and an old log must not stay.
{ : > "$OUT"; } 2>/dev/null || die "--out cannot be written: $OUT"

ATTEMPTED=1
echo "creating $NAME in $PROJECT, $ZONE, $TYPE"
gcloud compute instances create "$NAME" --project="$PROJECT" --zone="$ZONE" --machine-type="$TYPE" \
  --image-family=ubuntu-2404-lts-amd64 --image-project=ubuntu-os-cloud \
  --provisioning-model=SPOT --max-run-duration=2h --instance-termination-action=DELETE \
  --no-address --no-service-account --no-scopes \
  --metadata-from-file="$METADATA" --quiet >/dev/null || {
    echo "harness-vm: the create failed" >&2
    exit 2
  }

harness_lines() {  # the harness's own lines: the log prefix up to the first "startup-script: " is removed
  tr -d '\r' < "$WORK/serial" | awk '{ i = index($0, "startup-script: "); print (i ? substr($0, i + 16) : $0) }'
}

: > "$WORK/serial"
: > "$WORK/fails"
DONE_LINE=""
GONE=0
DEADLINE=$((SECONDS + 10#$MINUTES * 60))
while :; do
  if gcloud compute instances get-serial-port-output "$NAME" --project="$PROJECT" --zone="$ZONE" --quiet >"$WORK/serial.new" 2>"$WORK/serial.err"; then
    mv "$WORK/serial.new" "$WORK/serial"
    : > "$WORK/serial.err"
    cp "$WORK/serial" "$OUT" || echo "harness-vm: could not save the serial log to $OUT" >&2
    harness_lines | grep -aE '^FAIL ' >> "$WORK/fails"
    DONE_LINE=$(harness_lines | grep -aE '^DONE pass=[0-9]+ fail=[0-9]+[[:space:]]*$' | tail -n 1 | grep -aoE 'DONE pass=[0-9]+ fail=[0-9]+')
    [ -z "$DONE_LINE" ] || break
  elif [ "$(vm_state)" = gone ]; then
    GONE=1
    break
  fi
  [ "$SECONDS" -lt "$DEADLINE" ] || break
  sleep "$POLL" &
  SLEEP_PID=$!
  wait "$SLEEP_PID"
  SLEEP_PID=""
done

echo "serial log: $OUT"
awk '!seen[$0]++' "$WORK/fails"
if [ -z "$DONE_LINE" ]; then
  if [ -s "$WORK/serial.err" ]; then
    echo "last serial read error: $(tail -n 1 "$WORK/serial.err")"
  fi
  if [ "$GONE" = 1 ]; then
    echo "no DONE line: the VM was preempted or self-deleted before it finished; nothing is left behind, so run it again"
  else
    echo "no DONE line within $MINUTES minutes; read the serial log"
  fi
  exit 3
fi
echo "$DONE_LINE"
[ "${DONE_LINE##*fail=}" = 0 ] || exit 1
exit 0
