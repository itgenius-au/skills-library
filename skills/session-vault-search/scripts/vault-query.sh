#!/usr/bin/env bash
# vault-query.sh - the sanctioned READ-ONLY path into your vault. Resolves the project, dataset and
# isolated SA config from ~/.claude/session-vault-setup.config.json (or SESSION_VAULT_CONFIG, via
# _vault.py) and runs one bq query as the vault SA. It REJECTS anything that is not a single read-only
# SELECT/WITH statement, so an agent can be allow-listed for this one command instead of raw
# `bq query`. Nothing is hardcoded.
#
# Usage:
#   vault-query.sh "SELECT ... FROM messages ..."      # \`PROJECT.DS.\` prefix optional; see below
#   vault-query.sh --format=json "SELECT ..."          # any bq --format is passed through
#
# The query runs against your own vault; reference tables as \`${PROJECT}.${DATASET}.messages\` or
# just rely on the default project/dataset the wrapper sets.
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ -f "$DIR/_vault.py" ]; then
  VAULT_PY="$DIR/_vault.py"
elif [ -f "$DIR/../../session-vault-setup/scripts/_vault.py" ]; then
  VAULT_PY="$DIR/../../session-vault-setup/scripts/_vault.py"
else
  echo "vault-query: _vault.py not found (looked beside this script and in ../../session-vault-setup/scripts/)" >&2
  exit 1
fi
VAULT_ENV="$(python3 "$VAULT_PY" --shell-env 2>/dev/null || true)"
eval "$VAULT_ENV"
if [ -z "${VAULT_BQ_PROJECT:-}" ]; then
  echo "vault-query: no BigQuery project resolved (set logging.bq_project or gcp.personal_project)." >&2
  exit 1
fi

FORMAT="csv"
SQL=""
for a in "$@"; do
  case "$a" in
    --format=*) FORMAT="${a#--format=}" ;;
    -h|--help)
      echo "Usage: vault-query.sh [--format=csv|json|pretty|...] \"SELECT ...\"" >&2
      exit 0 ;;
    --*) echo "vault-query: unknown option: $a" >&2; exit 2 ;;
    *) SQL="$a" ;;
  esac
done

if [ -z "${SQL// /}" ]; then
  echo "vault-query: no SQL given." >&2
  exit 2
fi

# Read-only guard. Validate the EXACT text that will run (never a stripped copy - stripping a
# comment and then running the original is how `SELECT '--'; DROP ...` slips through). A sanctioned
# read query needs no comments or statement separators, so reject them outright rather than trying
# to parse SQL: no ';' (multi-statement), no '--' or '/* */' comments (evasion), a SELECT/WITH first
# word, and no write/DDL verb anywhere.
case "$SQL" in
  *";"*)  echo "vault-query: ';' (multiple statements) is not allowed." >&2; exit 2 ;;
  *"--"*) echo "vault-query: SQL comments ('--') are not allowed." >&2; exit 2 ;;
  *"/*"*) echo "vault-query: block comments ('/*') are not allowed." >&2; exit 2 ;;
esac
first_word="$(printf '%s' "$SQL" | awk '{print toupper($1); exit}')"
case "$first_word" in
  SELECT|WITH) ;;
  *) echo "vault-query: only read-only SELECT/WITH queries are allowed (got: ${first_word:-empty})." >&2; exit 2 ;;
esac
if printf '%s' "$SQL" | grep -qiE '(^|[^A-Za-z])(INSERT|UPDATE|DELETE|MERGE|DROP|CREATE|ALTER|TRUNCATE|GRANT|REVOKE|CALL|EXPORT|LOAD|REPLACE)([^A-Za-z]|$)'; then
  echo "vault-query: the query contains a write/DDL keyword; only read-only SELECT/WITH is allowed." >&2
  exit 2
fi

# Default the dataset so an unqualified table (FROM messages) resolves to the vault, not an ambient
# default that could point elsewhere.
export CLOUDSDK_CONFIG="$VAULT_GCLOUD_CONFIG"
exec bq query --project_id="$VAULT_BQ_PROJECT" --dataset_id="$VAULT_BQ_DATASET" \
  --nouse_legacy_sql --format="$FORMAT" "$SQL"
