#!/usr/bin/env bash
# session-vault-search full local gate: shellcheck, bash behavior tests, and de-personalization scrub.
set +e

SV="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
rc=0

echo "===== shellcheck ====="
if find "$SV" -name '*.sh' -not -path '*/schedulers/*' -exec shellcheck {} +; then
  echo "shellcheck clean"
else
  rc=1
fi

echo "===== bash behavior tests ====="
bash "$SV/tests/test_vault_query.sh" || rc=1

echo "===== pytest ====="
python3 -m pytest -q "$SV/tests/test_trigger_audit.py" || rc=1

echo "===== scrub ====="
bash "$SV/../../session-vault-setup/scripts/scrub-check.sh" "$(cd "$SV/.." && pwd)" || rc=1

echo "===== TOTAL rc=$rc ====="
exit "$rc"
