#!/usr/bin/env bash
# session-vault-setup full local gate: shellcheck, py_compile, pytest, bash behavior tests, the
# de-personalization scrub, and setup-vault.sh --dry-run (Checkpoint D).
set +e

SV="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
rc=0

echo "===== shellcheck ====="
if find "$SV" -name '*.sh' -not -path '*/schedulers/*' -exec shellcheck {} +; then
  echo "shellcheck clean"
else
  rc=1
fi

echo "===== py_compile ====="
if find "$SV" -name '*.py' -exec python3 -m py_compile {} +; then
  echo "py_compile clean"
else
  rc=1
fi

echo "===== pytest ====="
if ( cd "$SV" && python3 -m pytest tests/ -q ); then :; else rc=1; fi

echo "===== bash behavior tests ====="
bash "$SV/tests/test_bq_timeout.sh"     || rc=1
bash "$SV/tests/test_hooks.sh"          || rc=1
bash "$SV/tests/test_insert_id.sh"      || rc=1
bash "$SV/tests/test_access_token.sh"   || rc=1
bash "$SV/tests/test_disabled_noop.sh"  || rc=1
bash "$SV/tests/test_sync_timestamps.sh" || rc=1
bash "$SV/tests/test_self_test.sh"      || rc=1
bash "$SV/tests/test_python_pin.sh"     || rc=1
bash "$SV/tests/test_iam_retry.sh"      || rc=1
bash "$SV/tests/test_cloudsdk_bin.sh"   || rc=1
bash "$SV/tests/test_windows_hook.sh"   || rc=1
bash "$SV/tests/test_windows_utf8.sh"   || rc=1
bash "$SV/tests/test_windows_setup.sh"  || rc=1
bash "$SV/tests/test_windows_cmd.sh"    || rc=1
bash "$SV/tests/test_win_bin.sh"        || rc=1
bash "$SV/tests/test_win_preamble.sh"   || rc=1
bash "$SV/tests/test_install_scripts.sh" || rc=1
bash "$SV/tests/test_sync_privacy.sh"   || rc=1
bash "$SV/tests/test_bad_lines.sh"      || rc=1
bash "$SV/tests/test_scrub_check.sh"    || rc=1

echo "===== scrub ====="
bash "$SV/scrub-check.sh" || rc=1

echo "===== setup-vault.sh --dry-run (Checkpoint D) ====="
SCRATCH="$(mktemp -d)"
printf '%s\n' '{ "gcp": {"personal_project":"example-project"}, "logging": {"enabled":true, "heartbeat_enabled":true, "backup_enabled":true} }' > "$SCRATCH/cfg.json"
if SESSION_VAULT_CONFIG="$SCRATCH/cfg.json" bash "$SV/setup-vault.sh" --dry-run; then :; else rc=1; fi
rm -rf "$SCRATCH"

echo "===== TOTAL rc=$rc ====="
exit "$rc"
