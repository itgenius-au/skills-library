#!/usr/bin/env bash
# Regression for the macOS / Linux python check. gcloud and bq need a newer python3 than some Macs
# ship (a stock 3.9 fails). Setup must (a) stop early with clear advice when bq cannot start, and
# (b) save a working CLOUDSDK_PYTHON into the config, because Claude Code sessions do not inherit
# an export from the setup shell (setup passed, real sessions logged nothing). A mock `bq` stands
# in for an old-python machine: `bq version` fails unless CLOUDSDK_PYTHON is set.
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SV="$(cd "$DIR/.." && pwd)"
fail=0

SCRATCH="$(mktemp -d)"
trap 'rm -rf "$SCRATCH"' EXIT

mkdir -p "$SCRATCH/oldpy" "$SCRATCH/newpy"
cat > "$SCRATCH/oldpy/bq" <<'EOF'
#!/usr/bin/env bash
[ -n "${CLOUDSDK_PYTHON:-}" ] || { echo "ERROR: python 3.9 is not supported" >&2; exit 1; }
exit 0
EOF
printf '#!/usr/bin/env bash\nexit 0\n' > "$SCRATCH/newpy/bq"
chmod +x "$SCRATCH/oldpy/bq" "$SCRATCH/newpy/bq"

printf '%s\n' '{ "gcp": {"personal_project":"example-project"}, "logging": {"enabled":true} }' > "$SCRATCH/cfg.json"
printf '%s\n' '{ "gcp": {"personal_project":"example-project"}, "logging": {"enabled":true, "cloudsdk_python":"/usr/bin/python3"} }' > "$SCRATCH/pinned.json"

run() {  # run MOCKDIR CONFIG [args...]
  local mock="$1" cfg="$2"; shift 2
  env -u CLOUDSDK_PYTHON VAULT_OS=Darwin SESSION_VAULT_CONFIG="$cfg" PATH="$SCRATCH/$mock:$PATH" \
    bash "$SV/setup-vault.sh" "$@" 2>&1
}

echo "--- old default python, nothing set: real run stops early with advice, config untouched ---"
before="$(cat "$SCRATCH/cfg.json")"
out="$(run oldpy "$SCRATCH/cfg.json" --yes)"; rc=$?
[ "$rc" -ne 0 ] || { echo "FAIL: real run did not stop on an old python"; fail=1; }
echo "$out" | grep -q 'bq does not start with your default python3' || { echo "FAIL: no python advice"; echo "$out"; fail=1; }
echo "$out" | grep -q 'CLOUDSDK_PYTHON=' || { echo "FAIL: advice does not show the CLOUDSDK_PYTHON re-run"; fail=1; }
echo "$out" | grep -q 'Proceed?' && { echo "FAIL: reached the confirm prompt before the python check"; fail=1; }
[ "$(cat "$SCRATCH/cfg.json")" = "$before" ] || { echo "FAIL: config changed on a stopped run"; fail=1; }

echo "--- old default python, nothing set: dry-run warns and continues ---"
out="$(run oldpy "$SCRATCH/cfg.json" --dry-run)"; rc=$?
[ "$rc" -eq 0 ] || { echo "FAIL: dry-run exited $rc"; echo "$out"; fail=1; }
echo "$out" | grep -q 'the real run stops here' || { echo "FAIL: dry-run did not say the real run stops"; fail=1; }

echo "--- CLOUDSDK_PYTHON set in the shell only, old default python: plan saves it to the config ---"
out="$(CLOUDSDK_PYTHON=/usr/bin/python3 VAULT_OS=Darwin SESSION_VAULT_CONFIG="$SCRATCH/cfg.json" PATH="$SCRATCH/oldpy:$PATH" \
        bash "$SV/setup-vault.sh" --dry-run 2>&1)"
echo "$out" | grep -q 'would save CLOUDSDK_PYTHON=/usr/bin/python3 as logging.cloudsdk_python' \
  || { echo "FAIL: shell-only CLOUDSDK_PYTHON not planned for the config"; echo "$out"; fail=1; }
echo "$out" | grep -q 'bq does not start' && { echo "FAIL: probe failed with a working CLOUDSDK_PYTHON"; fail=1; }

echo "--- CLOUDSDK_PYTHON set but the default python works: nothing is pinned ---"
out="$(CLOUDSDK_PYTHON=/usr/bin/python3 VAULT_OS=Darwin SESSION_VAULT_CONFIG="$SCRATCH/cfg.json" PATH="$SCRATCH/newpy:$PATH" \
        bash "$SV/setup-vault.sh" --dry-run 2>&1)"
echo "$out" | grep -q 'would save CLOUDSDK_PYTHON' && { echo "FAIL: pinned when not needed"; fail=1; }

echo "--- already pinned in the config: probe passes, no second save ---"
out="$(run oldpy "$SCRATCH/pinned.json" --dry-run)"; rc=$?
[ "$rc" -eq 0 ] || { echo "FAIL: pinned dry-run exited $rc"; echo "$out"; fail=1; }
echo "$out" | grep -q 'bq does not start' && { echo "FAIL: config pin not used by the probe"; fail=1; }
echo "$out" | grep -q 'would save CLOUDSDK_PYTHON' && { echo "FAIL: re-saved an existing pin"; fail=1; }

echo "--- dry-run plan names the fresh-login step ---"
out="$(run newpy "$SCRATCH/cfg.json" --dry-run)"
echo "$out" | grep -q 'would refresh the gcloud login' || { echo "FAIL: no fresh-login step in the plan"; fail=1; }

if [ "$fail" -eq 0 ]; then
  echo "PASS: python check (stops early on an old python; saves a shell-only CLOUDSDK_PYTHON to the config)"
else
  exit 1
fi
