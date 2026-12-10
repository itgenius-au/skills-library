#!/usr/bin/env bash
# session-vault-setup setup: provision your BigQuery vault + install the hooks and scheduler.
#
# Idempotent (safe to re-run). --dry-run prints the full plan and makes NO changes and needs
# no cloud credentials. The real run is confirm-gated. Everything targets YOUR OWN
# agent-{firstname} project, read from ~/.claude/session-vault-setup.config.json via _vault.py.
#
# What it does (real run):
#   - ensures the BigQuery dataset + messages table (+ session_heartbeat if heartbeat is on)
#   - creates a least-privilege service account, its key (stored in your Secret Manager), and BigQuery IAM
#   - activates that SA into an isolated gcloud config so non-interactive jobs never hit the
#     Google session-control reauth wall
#   - (if backup enabled) creates a GCS bucket with a 35-day lifecycle rule + storage IAM
#   - copies the scripts to ~/.claude/session-vault, wires the two Claude Code hooks, and
#     installs the OS scheduler (launchd on macOS; cron + optional systemd timer on Linux)
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# Windows python defaults to cp1252 and fails on UTF-8 files (settings.json); force UTF-8 for every python below.
export PYTHONUTF8=1
DRY_RUN=0
ASSUME_YES=0

usage() {
  cat <<'EOF'
Usage: setup-vault.sh [--dry-run] [--yes]
  --dry-run   Print the plan and exit; make no changes; no credentials needed.
  --yes, -y   Skip the confirmation prompt (for a real, mutating run).
EOF
}

for a in "$@"; do
  case "$a" in
    --dry-run) DRY_RUN=1 ;;
    -y|--yes)  ASSUME_YES=1 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "unknown argument: $a" >&2; usage; exit 2 ;;
  esac
done

log()  { printf '%s\n' "$*"; }
step() { printf '\n== %s ==\n' "$*"; }
fail_exit() { log "  FAILED: $1 - stopping (no success reported for later steps). Fix and re-run (idempotent)."; exit 1; }

# The install self-test (vault_self_test): push one row through the real hook and confirm it lands.
# shellcheck source=lib/vault-selftest.sh
# shellcheck disable=SC1091
. "$DIR/lib/vault-selftest.sh" 2>/dev/null || true
# Windows Task Scheduler render helpers (safe quoting for cmd.exe + bash).
# shellcheck source=lib/win-schtasks.sh
# shellcheck disable=SC1091
. "$DIR/lib/win-schtasks.sh" 2>/dev/null || true

# Refuse a path we would create/activate/remove if it is empty, root, or the home dir itself.
safe_dir() {
  case "${HOME:-}" in /?*) ;; *) return 1 ;; esac
  case "$1" in
    ""|"/"|"$HOME"|"$HOME/") return 1 ;;
    /*) return 0 ;;
    *) return 1 ;;
  esac
}

# HOME must be a real absolute path: all install paths and rendered unit files derive from it.
case "${HOME:-}" in /?*) ;; *) log "HOME is not a usable absolute path; refusing to run."; exit 1 ;; esac

# True when "$@" runs a real Python 3 (the Microsoft Store placeholder exits 49 and runs nothing).
python_ok() { "$@" -c 'import sys; sys.exit(0 if sys.version_info[0] == 3 else 1)' >/dev/null 2>&1; }

# Windows (Git Bash): `python3` is often the Microsoft Store placeholder, so the first python3 call
# below stopped setup with "Python was not found". Resolve a real Python BEFORE that call, in this
# order: the vault's own shim from an earlier install (references/windows.md, made by hand today),
# python3, python, the `py -3` launcher. When
# python3 itself is not usable, a temporary shim makes the found one `python3` for this run and its
# child processes. No-op on macOS and Linux.
resolve_python_windows() {
  case "${VAULT_OS:-$(uname -s)}" in MINGW*|MSYS*|CYGWIN*) ;; *) return 0 ;; esac
  local vbin="$HOME/.claude/session-vault/bin" exe="" args=""
  if [ -x "$vbin/python3" ] && python_ok "$vbin/python3"; then
    PATH="$vbin:$PATH"; export PATH; return 0
  fi
  python_ok python3 && return 0
  if exe="$(command -v python 2>/dev/null)" && [ -n "$exe" ] && python_ok "$exe"; then
    args=""
  elif exe="$(command -v py 2>/dev/null)" && [ -n "$exe" ] && python_ok "$exe" -3; then
    args="-3"
  else
    log "No working Python 3 found. On Windows, python3 is often the Microsoft Store placeholder."
    log "Install Python 3 from python.org (tick 'Add python.exe to PATH'), open a new Git Bash, re-run."
    exit 1
  fi
  PY_SHIM_DIR="$(mktemp -d)" || { log "could not create a temp folder for the python3 shim"; exit 1; }
  trap 'rm -rf -- "$PY_SHIM_DIR"' EXIT
  # Single-quote the path for sh ('\'' for each '), so $, backticks and spaces stay literal.
  local q
  q="$(printf '%s' "$exe" | sed "s/'/'\\\\''/g")"
  printf "#!/bin/sh\nexec '%s' %s \"\$@\"\n" "$q" "$args" > "$PY_SHIM_DIR/python3"
  chmod +x "$PY_SHIM_DIR/python3"
  PATH="$PY_SHIM_DIR:$PATH"; export PATH
  python_ok python3 || { log "the python3 shim for '$exe' does not run; stopping."; exit 1; }
  log "Windows: python3 is not a working Python here; using $exe${args:+ $args} for this run."
}
resolve_python_windows

# The logging.cloudsdk_python value saved in the config ("" when none).
vault_pinned_python() {
  # tr: a native Windows jq.exe ends its output with CRLF.
  python3 "$DIR/_vault.py" --json 2>/dev/null | jq -r '.cloudsdk_python // ""' 2>/dev/null | tr -d '\r' || true
}

# The logging.cloudsdk_bin value saved in the config ("" when none).
vault_cloudsdk_bin() {
  # tr: a native Windows jq.exe ends its output with CRLF.
  python3 "$DIR/_vault.py" --json 2>/dev/null | jq -r '.cloudsdk_bin // ""' 2>/dev/null | tr -d '\r' || true
}

# macOS / Linux: gcloud and bq need a newer python3 than some Macs ship (a stock 3.9 fails). Check
# BEFORE the preflight, which runs gcloud and would otherwise fail with a vague "could not run".
# Uses CLOUDSDK_PYTHON when set (this shell or the config pin), else the python bq finds itself.
probe_python_unix() {
  case "${VAULT_OS:-$(uname -s)}" in MINGW*|MSYS*|CYGWIN*) return 0 ;; esac
  command -v bq >/dev/null 2>&1 || return 0   # a missing bq is reported by the preflight
  bq version >/dev/null 2>&1 && return 0
  step "Python for gcloud/bq"
  if [ -n "${CLOUDSDK_PYTHON:-}" ]; then
    log "  bq does not start with CLOUDSDK_PYTHON=$CLOUDSDK_PYTHON. Point it at a newer python3."
  else
    log "  bq does not start with your default python3 ($(python3 --version 2>&1))."
  fi
  log "  gcloud needs a newer Python. Install one (macOS: brew install python@3.12), then re-run:"
  log "    CLOUDSDK_PYTHON=\"\$(command -v python3.12)\" bash $DIR/setup-vault.sh"
  log "  Setup saves it to the config, so your Claude sessions use it too. No shell profile edit needed."
  [ "$DRY_RUN" = 1 ] && { log "  (dry-run: continuing; the real run stops here)"; return 0; }
  exit 1
}

# --- config ---------------------------------------------------------------
VAULT_ENV="$(python3 "$DIR/_vault.py" --shell-env 2>/dev/null || true)"
eval "$VAULT_ENV"
probe_python_unix

step "Config + preflight (~/.claude/session-vault-setup.config.json)"
# --check resolves the config AND runs the live preflight (tools on PATH, gcloud login). A real
# run enforces the login (--require-auth); a --dry-run does not, so it stays credential-free.
CHECK_ARGS=(--check)
[ "$DRY_RUN" = 0 ] && CHECK_ARGS+=(--require-auth)
if ! python3 "$DIR/_vault.py" "${CHECK_ARGS[@]}"; then
  log ""
  log "Fix the problems above, then re-run."
  exit 1
fi
if [ "${VAULT_ENABLED:-0}" != "1" ]; then
  log ""
  log "logging.enabled is false. Set it to true in ~/.claude/session-vault-setup.config.json, then re-run."
  exit 1
fi
if [ -z "${VAULT_BQ_PROJECT:-}" ]; then
  log "No BigQuery project resolved (set logging.bq_project or gcp.personal_project)."
  exit 1
fi

# --- derived values -------------------------------------------------------
PROJECT="$VAULT_BQ_PROJECT"
DATASET="$VAULT_BQ_DATASET"
SA_NAME="local-session-sync"
SA_EMAIL="${SA_NAME}@${PROJECT}.iam.gserviceaccount.com"
GCLOUD_CONFIG="$VAULT_GCLOUD_CONFIG"
SA_SECRET="$VAULT_SA_SECRET"
BUCKET="$VAULT_GCS_BUCKET"
INSTALL_DIR="$HOME/.claude/session-vault"
SETTINGS="$HOME/.claude/settings.json"
LABEL_PREFIX="com.itgenius.session-vault"
BASH_EXE=""  # resolved in install_schedulers_windows (Windows only)
SA_CREATED=0 # set to 1 by ensure_sa when this run creates the SA (grant_bq_iam then retries)
# Classify the OS. VAULT_OS overrides the uname probe so the Windows branch is testable on Linux.
OS="${VAULT_OS:-$(uname -s)}"
case "$OS" in
  Darwin)              OS_CLASS="macos" ;;
  MINGW*|MSYS*|CYGWIN*) OS_CLASS="windows" ;;
  *)                   OS_CLASS="linux" ;;
esac
case "$OS_CLASS" in
  macos)
    LOG_DIR="$HOME/Library/Logs"
    PATH_VALUE="/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:$HOME/.local/bin" ;;
  windows)
    # Git Bash paths. The Cloud SDK bin + a local bin/ (jq.exe, python3 shim) must be on PATH;
    # scheduled jobs get this via the .cmd wrapper.
    LOG_DIR="$HOME/.local/state/session-vault"
    # The SDK folder is the one this shell finds gcloud in (a per-user install lives under
    # AppData/Local, an all-users one under Program Files (x86)); the old fixed path is the fallback.
    WIN_SDK_BIN="$(dirname "$(command -v gcloud 2>/dev/null || echo /x/gcloud)")"
    case "$WIN_SDK_BIN" in
      /x|*:*) WIN_SDK_BIN="/c/Program Files (x86)/Google/Cloud SDK/google-cloud-sdk/bin" ;;
    esac
    PATH_VALUE="$INSTALL_DIR/bin:$WIN_SDK_BIN:/usr/bin:/bin" ;;
  *)
    LOG_DIR="$HOME/.local/state/session-vault"
    PATH_VALUE="/usr/local/bin:/usr/bin:/bin:$HOME/.local/bin" ;;
esac

if ! safe_dir "$GCLOUD_CONFIG"; then
  log "Refusing unsafe logging.gcloud_config_dir: '$GCLOUD_CONFIG' (must be an absolute path, not / or \$HOME)."
  exit 1
fi
# This value is substituted into cron/launchd/systemd unit files. Restrict it to safe path
# characters so it can never inject shell metacharacters, whitespace, or newlines into them.
case "$GCLOUD_CONFIG" in
  *[!A-Za-z0-9_./-]*)
    log "Refusing logging.gcloud_config_dir with unsafe characters: '$GCLOUD_CONFIG' (allowed: A-Z a-z 0-9 _ . / -)."
    exit 1 ;;
esac

# --- plan -----------------------------------------------------------------
step "Plan"
log "  OS               : $OS"
log "  BigQuery project : $PROJECT"
log "  Dataset          : $DATASET  (tables: messages$([ "${VAULT_HEARTBEAT_ENABLED:-0}" = 1 ] && printf ', session_heartbeat'))"
log "  Service account  : $SA_EMAIL  (roles: bigquery.jobUser, bigquery.dataEditor)"
log "  SA key secret    : $SA_SECRET  (in your Secret Manager project $PROJECT)"
log "  Isolated config  : $GCLOUD_CONFIG"
log "  Install dir      : $INSTALL_DIR"
log "  Hooks            : UserPromptSubmit + Stop -> $SETTINGS"
log "  Heartbeat        : $([ "${VAULT_HEARTBEAT_ENABLED:-0}" = 1 ] && echo ON || echo off)"
log "  GCS backup       : $([ "${VAULT_BACKUP_ENABLED:-0}" = 1 ] && echo "ON -> gs://$BUCKET (35d lifecycle)" || echo off)"
case "$OS_CLASS" in
  macos)   log "  Scheduler        : launchd" ;;
  windows) log "  Scheduler        : Task Scheduler (schtasks; no 15s heartbeat on Windows)" ;;
  *)       log "  Scheduler        : cron + systemd (heartbeat)" ;;
esac

if [ "$DRY_RUN" = 1 ]; then
  log ""
  log "(dry-run) The steps below would run. No changes were made."
fi

if [ "$DRY_RUN" = 0 ] && [ "$ASSUME_YES" = 0 ]; then
  printf '\nProceed? This creates cloud resources in %s. [y/N] ' "$PROJECT"
  read -r ans
  case "$ans" in
    y|Y|yes|YES) ;;
    *) log "Aborted."; exit 1 ;;
  esac
fi

# --- helpers --------------------------------------------------------------
render_template() {
  # render_template SRC DST  - fill the __TOKENS__ from the derived values
  sed -e "s#__INSTALL_DIR__#${INSTALL_DIR}#g" \
      -e "s#__HOME__#${HOME}#g" \
      -e "s#__PATH__#${PATH_VALUE}#g" \
      -e "s#__GCLOUD_CONFIG__#${GCLOUD_CONFIG}#g" \
      -e "s#__LABEL_PREFIX__#${LABEL_PREFIX}#g" \
      -e "s#__LOG_DIR__#${LOG_DIR}#g" \
      "$1" > "$2"
}

# --- provisioning steps (each is a no-op print under --dry-run) ------------
ensure_dataset() {
  step "BigQuery dataset"
  if [ "$DRY_RUN" = 1 ]; then log "  [dry-run] ensure dataset ${PROJECT}:${DATASET}"; return; fi
  if bq --project_id="$PROJECT" show --dataset "${PROJECT}:${DATASET}" >/dev/null 2>&1; then
    log "  dataset ${DATASET} exists"
  else
    # --force: a show that failed for another reason (an expired login, a slow first call) must
    # not turn an existing dataset into a hard "already exists" failure.
    bq --project_id="$PROJECT" mk --force --dataset "${PROJECT}:${DATASET}" || fail_exit "create dataset"
    log "  ensured dataset ${DATASET}"
  fi
}

ensure_table() {
  local tbl="$1" schema="$2"
  if [ "$DRY_RUN" = 1 ]; then log "  [dry-run] ensure table ${DATASET}.${tbl} (schema $schema)"; return; fi
  if bq --project_id="$PROJECT" show "${PROJECT}:${DATASET}.${tbl}" >/dev/null 2>&1; then
    log "  table ${tbl} exists"
  else
    bq --project_id="$PROJECT" mk --force --table "${PROJECT}:${DATASET}.${tbl}" "$DIR/schema/${schema}" \
      || fail_exit "create table ${tbl}"
    log "  ensured table ${tbl}"
  fi
}

ensure_sa() {
  step "Service account"
  if [ "$DRY_RUN" = 1 ]; then log "  [dry-run] ensure SA ${SA_EMAIL}"; return; fi
  if gcloud iam service-accounts describe "$SA_EMAIL" --project="$PROJECT" >/dev/null 2>&1; then
    log "  SA exists"
  else
    gcloud iam service-accounts create "$SA_NAME" --project="$PROJECT" \
      --display-name="session-vault local session sync (least-priv)" \
      || fail_exit "create service account"
    SA_CREATED=1
    log "  created SA ${SA_EMAIL}"
  fi
}

# Run one IAM call until it works. A service account created seconds ago can be "not found" by IAM
# for a minute or two (issue #957: the first run failed here and a re-run worked). So a failed try
# is retried when this run created the SA, or when the error says the SA "does not exist" (a re-run
# soon after). Up to 6 tries, waiting 5 s, then double, up to 60 s (2 min 15 s of waiting at most).
# Any other error on an SA that already existed fails at once. The error text is always shown.
retry_iam() {
  local label="$1"; shift
  local tries=6 wait=5 n=1 errf
  errf="$(mktemp)" || { "$@"; return; }
  while :; do
    if "$@" 2>"$errf"; then rm -f "$errf"; return 0; fi
    cat "$errf" >&2
    [ "$n" -lt "$tries" ] || break
    if [ "${SA_CREATED:-0}" != 1 ] && ! grep -qi 'does not exist' "$errf"; then break; fi
    log "  ${label}: try ${n} of ${tries} failed (a new service account can take a minute or two to reach IAM); waiting ${wait}s"
    sleep "$wait"
    n=$((n + 1))
    wait=$((wait * 2)); [ "$wait" -le 60 ] || wait=60
  done
  rm -f "$errf"
  return 1
}

# jobUser must be project-level (to run load/query jobs).
_grant_job_user() {
  gcloud projects add-iam-policy-binding "$PROJECT" \
    --member="serviceAccount:${SA_EMAIL}" --role="roles/bigquery.jobUser" --condition=None >/dev/null
}

# dataEditor is scoped to the vault DATASET only (via the dataset ACL), so the laptop-resident SA key
# cannot read or modify any other dataset in the project. Re-read on every try, so a retry never
# writes back a stale etag. bq can print its error on stdout, so the update's stdout goes to stderr,
# where retry_iam reads it.
_grant_dataset_editor() {
  local acl updated rc=1
  acl="$(mktemp)" || return 1
  updated="$(mktemp)" || { rm -f "$acl"; return 1; }
  if ! bq --project_id="$PROJECT" show --format=prettyjson "${PROJECT}:${DATASET}" > "$acl"; then
    cat "$acl" >&2  # bq's error text, if it went to stdout
  elif python3 "$DIR/lib/dataset-acl.py" "$SA_EMAIL" < "$acl" > "$updated" \
     && bq update --source "$updated" "${PROJECT}:${DATASET}" 1>&2; then
    rc=0
  fi
  rm -f "$acl" "$updated"
  return "$rc"
}

grant_bq_iam() {
  step "BigQuery IAM"
  if [ "$DRY_RUN" = 1 ]; then log "  [dry-run] grant bigquery.jobUser (project) + bigquery.dataEditor (dataset ${DATASET})"; return; fi
  retry_iam "grant bigquery.jobUser" _grant_job_user \
    || fail_exit "grant bigquery.jobUser"
  retry_iam "grant bigquery.dataEditor" _grant_dataset_editor \
    || fail_exit "grant bigquery.dataEditor on dataset ${DATASET} (read, compute or apply the dataset ACL)"
  log "  granted bigquery.jobUser (project) + bigquery.dataEditor (dataset ${DATASET})"
}

ensure_key_and_activate() {
  step "SA key + isolated gcloud config"
  if [ "$DRY_RUN" = 1 ]; then
    log "  [dry-run] ensure Secret Manager secret ${SA_SECRET} holds an SA key; activate SA into ${GCLOUD_CONFIG}"
    return
  fi
  mkdir -p "$GCLOUD_CONFIG" || fail_exit "create ${GCLOUD_CONFIG}"
  local keyfile="${GCLOUD_CONFIG}/${SA_NAME}.json"
  if gcloud secrets describe "$SA_SECRET" --project="$PROJECT" >/dev/null 2>&1; then
    log "  Secret Manager secret ${SA_SECRET} exists; pulling key"
    ( umask 177; gcloud secrets versions access latest --secret="$SA_SECRET" --project="$PROJECT" > "$keyfile" ) \
      || fail_exit "pull SA key from Secret Manager"
  else
    log "  creating SA key + Secret Manager secret ${SA_SECRET}"
    local tmpkey
    tmpkey="$(mktemp)"
    ( umask 177; gcloud iam service-accounts keys create "$tmpkey" --iam-account="$SA_EMAIL" --project="$PROJECT" ) \
      || { rm -f "$tmpkey"; fail_exit "create SA key"; }
    gcloud secrets create "$SA_SECRET" --project="$PROJECT" --replication-policy="automatic" --data-file="$tmpkey" >/dev/null \
      || { rm -f "$tmpkey"; fail_exit "create Secret Manager secret ${SA_SECRET}"; }
    ( umask 177; cp "$tmpkey" "$keyfile" ) || { rm -f "$tmpkey"; fail_exit "write keyfile"; }
    rm -f "$tmpkey"
  fi
  chmod 600 "$keyfile" || fail_exit "chmod keyfile"
  # If activation fails the stored key may be stale (rotated/deleted in IAM): deleting the Secret Manager
  # secret and re-running takes the create-key branch and re-mints.
  # env -u CLOUDSDK_AUTH_ACCESS_TOKEN on every SA-path call: an ambient token outranks the SA.
  env -u CLOUDSDK_AUTH_ACCESS_TOKEN CLOUDSDK_CONFIG="$GCLOUD_CONFIG" gcloud auth activate-service-account --key-file="$keyfile" >/dev/null \
    || fail_exit "activate SA (if the key is stale, delete Secret Manager secret ${SA_SECRET} and re-run)"
  env -u CLOUDSDK_AUTH_ACCESS_TOKEN CLOUDSDK_CONFIG="$GCLOUD_CONFIG" gcloud config set project "$PROJECT" >/dev/null 2>&1 \
    || log "  (note: could not set default project in the isolated config; scripts pass --project_id anyway)"
  env -u CLOUDSDK_AUTH_ACCESS_TOKEN CLOUDSDK_CONFIG="$GCLOUD_CONFIG" gcloud config set disable_usage_reporting True >/dev/null 2>&1 || true
  log "  SA activated in ${GCLOUD_CONFIG}"
}

ensure_bucket() {
  [ "${VAULT_BACKUP_ENABLED:-0}" = "1" ] || return 0
  step "GCS backup bucket"
  if [ "$DRY_RUN" = 1 ]; then log "  [dry-run] ensure gs://${BUCKET} + 35d lifecycle + storage.objectAdmin to ${SA_EMAIL}"; return; fi
  if gcloud storage buckets describe "gs://${BUCKET}" >/dev/null 2>&1; then
    log "  bucket exists"
  else
    gcloud storage buckets create "gs://${BUCKET}" --project="$PROJECT" --uniform-bucket-level-access \
      || fail_exit "create bucket gs://${BUCKET}"
    log "  created gs://${BUCKET}"
  fi
  local lc
  lc="$(mktemp)"
  printf '%s\n' '{"rule":[{"action":{"type":"Delete"},"condition":{"age":35}}]}' > "$lc"
  gcloud storage buckets update "gs://${BUCKET}" --lifecycle-file="$lc" >/dev/null \
    || { rm -f "$lc"; fail_exit "set bucket lifecycle"; }
  rm -f "$lc"
  gcloud storage buckets add-iam-policy-binding "gs://${BUCKET}" \
    --member="serviceAccount:${SA_EMAIL}" --role="roles/storage.objectAdmin" >/dev/null \
    || fail_exit "grant storage.objectAdmin on gs://${BUCKET}"
  log "  lifecycle (35d) + storage.objectAdmin set"
}

install_scripts() {
  step "Install scripts -> ${INSTALL_DIR}"
  if [ "$DRY_RUN" = 1 ]; then log "  [dry-run] copy scripts + lib to ${INSTALL_DIR}, chmod +x"; return; fi
  mkdir -p "${INSTALL_DIR}/lib" "${INSTALL_DIR}/schema" || fail_exit "create ${INSTALL_DIR}"
  cp "$DIR"/_vault.py \
     "$DIR"/bq-log-prompt.sh "$DIR"/bq-log-response.sh "$DIR"/session-heartbeat.sh \
     "$DIR"/sync-transcripts-to-bq.sh "$DIR"/vault-flush-offsets.py \
     "$DIR"/sync-subagents-to-bq.py "$DIR"/sync-codex-transcripts-to-bq.py \
     "$DIR"/sync-antigravity-transcripts-to-bq.py \
     "$DIR"/backup-transcripts-to-gcs.py \
     "$DIR"/setup-vault.sh "$DIR"/uninstall-vault.sh "${INSTALL_DIR}/" \
     || fail_exit "copy scripts"
  cp "$DIR"/lib/bq-timeout.sh "$DIR"/lib/merge-hooks.py "$DIR"/lib/dataset-acl.py \
     "$DIR"/lib/parse-transcript.jq "$DIR"/lib/vault-selftest.sh "$DIR"/lib/win-schtasks.sh \
     "$DIR"/lib/redact.py "$DIR"/lib/rows-filter.py "$DIR"/lib/skip-bad-lines.py \
     "${INSTALL_DIR}/lib/" \
     || fail_exit "copy lib"
  cp "$DIR"/schema/*.json "${INSTALL_DIR}/schema/" || fail_exit "copy schema"
  chmod +x "${INSTALL_DIR}"/*.sh "${INSTALL_DIR}"/*.py 2>/dev/null || fail_exit "make installed scripts executable"
  if [ "${OS_CLASS:-}" = "windows" ]; then install_win_bin; fi
  log "  installed"
}

# Windows: every vault .sh puts ${INSTALL_DIR}/bin first on PATH, because Claude Code and Task
# Scheduler start them with a bare PATH where python3 is the Microsoft Store placeholder. Write a
# python3 shim there for the Python this run resolved, and copy jq.exe when no working jq is
# already there. An existing working shim is kept (it may point at a Python you chose by hand).
install_win_bin() {
  local vbin="${INSTALL_DIR}/bin" exe q jqp
  mkdir -p "$vbin" || fail_exit "create $vbin"
  # Keep an existing shim only when it works and runs a base interpreter, not a virtualenv's.
  if ! { [ -x "$vbin/python3" ] && python_ok "$vbin/python3" \
         && "$vbin/python3" -c 'import sys; sys.exit(0 if sys.prefix == sys.base_prefix else 1)' >/dev/null 2>&1; }; then
    # The base interpreter, not a virtualenv's: a venv deleted later would break every hook.
    exe="$(python3 -c 'import sys; print(getattr(sys, "_base_executable", "") or sys.executable)' 2>/dev/null | tr -d '\r')"
    command -v cygpath >/dev/null 2>&1 && exe="$(cygpath -u "$exe" 2>/dev/null || printf '%s' "$exe")"
    [ -n "$exe" ] || fail_exit "find the python executable for the bin/python3 shim"
    q="$(printf '%s' "$exe" | sed "s/'/'\\\\''/g")"
    printf "#!/bin/sh\nexec '%s' \"\$@\"\n" "$q" > "$vbin/python3" || fail_exit "write $vbin/python3"
    chmod +x "$vbin/python3"
    python_ok "$vbin/python3" || fail_exit "the bin/python3 shim for '$exe' does not run"
    log "  bin/python3 -> $exe"
  fi
  # jq: the hooks, and lib/skip-bad-lines.py through native python, run the jq in bin/, so it must
  # be a real program that runs on its own. A copied package-manager launcher (a scoop shim needs
  # the jq.shim file beside it) does not, so check that the copy runs, and stop when it does not.
  # Check it with a bare PATH, as Claude Code starts the hooks: a launcher that needs this
  # shell's PATH must fail here, not later in a hook.
  if ! PATH="$vbin:/usr/bin:/bin" "$vbin/jq" --version >/dev/null 2>&1; then
    jqp="$(command -v jq 2>/dev/null || true)"
    case "$jqp" in
      /*)
        cp "$jqp" "$vbin/" || fail_exit "copy $jqp to $vbin"
        if ! PATH="$vbin:/usr/bin:/bin" "$vbin/jq" --version >/dev/null 2>&1; then
          rm -f "$vbin/jq" "$vbin/jq.exe"
          fail_exit "the copy of $jqp does not run on its own (a package-manager shim?); put a standalone jq.exe (jqlang.org) in $vbin, then re-run"
        fi
        log "  bin/$(basename "$jqp") copied from $jqp" ;;
      *) fail_exit "jq is not on PATH; put a standalone jq.exe (jqlang.org) in $vbin, then re-run" ;;
    esac
  fi
  return 0
}

install_hooks() {
  step "Claude Code hooks -> ${SETTINGS}"
  local ph="${INSTALL_DIR}/bq-log-prompt.sh" rh="${INSTALL_DIR}/bq-log-response.sh"
  # Windows: Claude Code needs each hook as "<bash.exe>" "<script>"; merge-hooks writes that form
  # and treats an existing wrapped or bare entry for the same script as already there. Use Git's
  # bin\bash.exe launcher (it sets up the MSYS PATH), not usr\bin\bash.exe, which does not.
  local wrap=() hb
  if [ "$OS_CLASS" = "windows" ]; then
    hb="$(detect_bash_exe)"
    case "$hb" in *'\usr\bin\bash.exe') hb="${hb%\\usr\\bin\\bash.exe}\\bin\\bash.exe" ;; esac
    wrap=(--bash-exe "$hb")
  fi
  if [ "$DRY_RUN" = 1 ]; then
    python3 "$DIR/lib/merge-hooks.py" --settings "$SETTINGS" --prompt-hook "$ph" --response-hook "$rh" \
      ${wrap[@]+"${wrap[@]}"} --dry-run
    return
  fi
  python3 "${INSTALL_DIR}/lib/merge-hooks.py" --settings "$SETTINGS" --prompt-hook "$ph" --response-hook "$rh" \
    ${wrap[@]+"${wrap[@]}"} \
    || fail_exit "wire Claude Code hooks into ${SETTINGS}"
}

install_one_launchd() {
  local name="$1"
  local label="${LABEL_PREFIX}.${name}"
  local tmpl="${DIR}/schedulers/launchd/${label}.plist.template"
  local dst="${HOME}/Library/LaunchAgents/${label}.plist"
  if [ "$DRY_RUN" = 1 ]; then log "  [dry-run] install launchd ${label}"; return; fi
  render_template "$tmpl" "$dst" || fail_exit "render launchd ${label}"
  launchctl bootout "gui/$(id -u)/${label}" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$dst" 2>/dev/null || launchctl load "$dst" 2>/dev/null \
    || log "  (note: launchctl could not load ${label}; run 'launchctl bootstrap gui/$(id -u) ${dst}' or re-login)"
  log "  launchd ${label} installed"
}

install_schedulers_mac() {
  step "Scheduler (launchd)"
  [ "$DRY_RUN" = 1 ] || mkdir -p "${HOME}/Library/LaunchAgents" "$LOG_DIR" 2>/dev/null || true
  install_one_launchd bq-sync
  install_one_launchd vault-flush
  [ "${VAULT_BACKUP_ENABLED:-0}" = "1" ] && install_one_launchd backup
  [ "${VAULT_HEARTBEAT_ENABLED:-0}" = "1" ] && install_one_launchd heartbeat
  return 0
}

install_schedulers_linux() {
  step "Scheduler (cron + systemd)"
  if [ "$DRY_RUN" = 1 ]; then
    log "  [dry-run] merge cron jobs (flush, bq-sync$([ "${VAULT_BACKUP_ENABLED:-0}" = 1 ] && printf ', backup'))"
    [ "${VAULT_HEARTBEAT_ENABLED:-0}" = 1 ] && log "  [dry-run] install systemd --user heartbeat timer"
    return 0
  fi
  mkdir -p "$LOG_DIR"
  local rendered existing
  rendered="$(mktemp)"
  render_template "${DIR}/schedulers/cron/crontab.template" "$rendered" \
    || { rm -f "$rendered"; fail_exit "render cron template"; }
  if [ "${VAULT_BACKUP_ENABLED:-0}" != "1" ]; then
    grep -v 'backup-transcripts-to-gcs.py' "$rendered" > "${rendered}.f" && mv "${rendered}.f" "$rendered"
  fi
  existing="$(crontab -l 2>/dev/null || true)"
  # Remove our block, then append a fresh one. The awk drops only a well-formed BEGIN..END pair;
  # an orphan END or an unterminated/mis-ordered BEGIN is preserved (flushed at EOF), so no
  # unrelated cron line is ever lost even if a prior run left malformed markers.
  {
    printf '%s\n' "$existing" | awk '
      BEGIN { inblk=0; buf="" }
      /^# BEGIN session-vault$/ { if (inblk) buf=buf $0 ORS; else { inblk=1; buf=$0 ORS } next }
      /^# END session-vault$/   { if (inblk) { inblk=0; buf="" } else print; next }
      { if (inblk) buf=buf $0 ORS; else print }
      END { if (inblk) printf "%s", buf }
    '
    echo "# BEGIN session-vault"
    grep -vE '^#|^[[:space:]]*$' "$rendered"
    echo "# END session-vault"
  } | crontab - || { rm -f "$rendered"; fail_exit "install cron block"; }
  rm -f "$rendered"
  log "  cron jobs installed"
  if [ "${VAULT_HEARTBEAT_ENABLED:-0}" = "1" ]; then
    if command -v systemctl >/dev/null 2>&1; then
      local ud="${HOME}/.config/systemd/user"
      mkdir -p "$ud"
      render_template "${DIR}/schedulers/systemd/session-vault-heartbeat.service.template" "${ud}/session-vault-heartbeat.service" \
        || fail_exit "render heartbeat.service"
      render_template "${DIR}/schedulers/systemd/session-vault-heartbeat.timer.template" "${ud}/session-vault-heartbeat.timer" \
        || fail_exit "render heartbeat.timer"
      # Linger keeps the --user manager (and the 15s timer) running after logout, e.g. on a
      # headless/SSH Linux box. Best-effort: it needs privilege and is a no-op where already on.
      loginctl enable-linger "$USER" >/dev/null 2>&1 || log "  (note: could not enable linger; timer pauses when you log out)"
      systemctl --user daemon-reload || fail_exit "systemd daemon-reload"
      systemctl --user enable --now session-vault-heartbeat.timer \
        || fail_exit "enable systemd heartbeat timer"
      log "  systemd heartbeat timer enabled"
    else
      log "  systemd not present; heartbeat unavailable on this host (the rest works)."
    fi
  fi
  return 0
}

# Windows only (trap 1): bq must use the Cloud SDK's bundled python, not the Microsoft Store stub,
# or every insert silently fails. Pin it in the LOCAL config (machine-local, non-secret) so the
# hooks (via shell-env) and the scheduled jobs (via the .cmd wrapper) both use it. No-op elsewhere.
detect_bundled_python() {
  local c
  for c in \
    "/c/Program Files (x86)/Google/Cloud SDK/google-cloud-sdk/platform/bundledpython/python.exe" \
    "/c/Program Files/Google/Cloud SDK/google-cloud-sdk/platform/bundledpython/python.exe" \
    "$HOME/AppData/Local/Google/Cloud SDK/google-cloud-sdk/platform/bundledpython/python.exe"; do
    if [ -f "$c" ]; then printf '%s' "$c"; return 0; fi
  done
  return 1
}

# macOS / Linux: save a working CLOUDSDK_PYTHON into the config when bq cannot start without it.
# The hooks run inside Claude Code, which does NOT inherit an export from the terminal you ran
# setup in, so a value that only lives in this shell makes setup pass and real sessions log
# nothing. The hooks and scheduled jobs read the config pin (_vault.py --shell-env).
persist_cloudsdk_python_unix() {
  [ -n "${CLOUDSDK_PYTHON:-}" ] || return 0
  [ -z "$(vault_pinned_python)" ] || return 0
  # Pin only when it is needed: if bq starts on the python it finds by itself, leave it alone.
  env -u CLOUDSDK_PYTHON bq version >/dev/null 2>&1 && return 0
  step "Save CLOUDSDK_PYTHON for the hooks"
  if [ "$DRY_RUN" = 1 ]; then
    log "  [dry-run] would save CLOUDSDK_PYTHON=$CLOUDSDK_PYTHON as logging.cloudsdk_python"
    return 0
  fi
  # Save the interpreter's absolute path: a relative or bare value would resolve differently in a
  # Claude session's working directory and PATH.
  local abs_py
  abs_py="$("$CLOUDSDK_PYTHON" -c 'import sys; print(sys.executable)' 2>/dev/null)"
  case "$abs_py" in
    /*) ;;
    *) fail_exit "resolve an absolute path for CLOUDSDK_PYTHON=$CLOUDSDK_PYTHON" ;;
  esac
  python3 "$DIR/_vault.py" --set-cloudsdk-python "$abs_py" 2>&1 | sed 's/^/  /'
  [ -n "$(vault_pinned_python)" ] \
    || fail_exit "save logging.cloudsdk_python (without it the hooks log nothing)"
}

# Save the folder(s) holding gcloud and bq as logging.cloudsdk_bin. Every vault script
# adds them to the END of its PATH (_vault.py --shell-env), so the hooks and the background jobs find
# gcloud/bq even when only your terminal's profile puts the Cloud SDK on PATH (issue #957: an SDK in
# ~/google-cloud-sdk/bin that only .zshrc added). Written only when the value changed. Windows too:
# Claude Code starts the hooks with a bare PATH that does not hold the SDK.
record_cloudsdk_bin() {
  step "Cloud SDK folder for the hooks and background jobs"
  local t p d dirs=""
  for t in gcloud bq; do
    p="$(command -v "$t" 2>/dev/null || true)"
    case "$p" in
      /*) ;;
      *) log "  (note: $t is not on PATH as a file; not saving logging.cloudsdk_bin)"; return 0 ;;
    esac
    d="$(dirname "$p")"
    case "$d" in
      *:*) log "  (note: '$d' has a ':' in it; not saving logging.cloudsdk_bin)"; return 0 ;;
    esac
    case ":$dirs:" in
      *":$d:"*) ;;
      *) dirs="${dirs:+$dirs:}$d" ;;
    esac
  done
  if [ "$(vault_cloudsdk_bin)" = "$dirs" ]; then
    log "  already saved: logging.cloudsdk_bin=$dirs"
    return 0
  fi
  if [ "$DRY_RUN" = 1 ]; then
    log "  [dry-run] would save logging.cloudsdk_bin=$dirs"
    return 0
  fi
  # Windows: Git Bash would rewrite the /c/... list into C:\...;C:\... on its way to a native python,
  # and the hooks need the MSYS form, so path conversion is switched off for this call. The script
  # path is then handed over in native form (cygpath -w). MSYS2_ARG_CONV_EXCL is ignored elsewhere.
  local vpy="$DIR/_vault.py" wpy=""
  if [ "${OS_CLASS:-}" = "windows" ] && command -v cygpath >/dev/null 2>&1 \
     && wpy="$(cygpath -w "$vpy" 2>/dev/null)" && [ -n "$wpy" ]; then
    MSYS2_ARG_CONV_EXCL='*' python3 "$wpy" --set-cloudsdk-bin "$dirs" 2>&1 | sed 's/^/  /'
  else
    python3 "$vpy" --set-cloudsdk-bin "$dirs" 2>&1 | sed 's/^/  /'
  fi
  # Windows: Claude Code starts the hooks with a bare PATH, so this saved folder is their only way
  # to find bq. Stop when it did not save, rather than install hooks that log nothing.
  if [ "${OS_CLASS:-}" = "windows" ] && [ "$(vault_cloudsdk_bin)" != "$dirs" ]; then
    fail_exit "save logging.cloudsdk_bin=$dirs (on Windows the hooks find bq only through it)"
  fi
  # Not fatal: the self-test below runs the hooks with the background jobs' PATH and fails loudly if
  # they still cannot find bq.
  [ "$(vault_cloudsdk_bin)" = "$dirs" ] \
    || log "  (note: could not save logging.cloudsdk_bin; the self-test shows whether the hooks find bq)"
}

pin_cloudsdk_python() {
  if [ "$OS_CLASS" != "windows" ]; then persist_cloudsdk_python_unix; return; fi
  step "Pin CLOUDSDK_PYTHON (Windows)"
  # Check the PERSISTED config, not the ambient env: an inherited CLOUDSDK_PYTHON export does not
  # give later hooks the pin, so we still need it written into the config.
  local configured
  configured="$(python3 "$DIR/_vault.py" --json 2>/dev/null | jq -r '.cloudsdk_python // ""' 2>/dev/null || true)"
  if [ -n "$configured" ]; then
    log "  already pinned in config: $configured"
    return 0
  fi
  local found
  found="$(detect_bundled_python)"
  if [ -z "$found" ]; then
    log "  could not auto-detect the Cloud SDK bundled python."
    log "  Set logging.cloudsdk_python in ~/.claude/session-vault-setup.config.json to its path, then re-run"
    log "  (else bq resolves the Microsoft Store python stub and every insert silently fails)."
    return 0
  fi
  if [ "$DRY_RUN" = 1 ]; then
    log "  [dry-run] would set logging.cloudsdk_python=$found in the config (idempotent, .bak)"
    return 0
  fi
  python3 "$DIR/_vault.py" --set-cloudsdk-python "$found" 2>&1 | sed 's/^/  /' \
    || log "  (note: could not write cloudsdk_python; set it manually)"
  # Re-resolve so this run's scheduled .cmd wrappers pick up the just-pinned value.
  eval "$(python3 "$DIR/_vault.py" --shell-env 2>/dev/null || true)"
}

# The .cmd wrapper dodges schtasks' 261-char /tr limit (trap 4): it sets CLOUDSDK_CONFIG (+ the
# pinned CLOUDSDK_PYTHON so the scheduled PYTHON jobs, which never eval shell-env, still find it),
# then calls Git Bash to run the job.
detect_bash_exe() {
  if command -v cygpath >/dev/null 2>&1; then
    local w
    w="$(cygpath -w "$(command -v bash)" 2>/dev/null)"
    if [ -n "$w" ]; then printf '%s' "$w"; return 0; fi
  fi
  printf '%s' 'C:\Program Files\Git\bin\bash.exe'
}

render_win_task() {
  # render_win_task NAME RUN_CMD TIME   (RUN_CMD's paths already vault_sq-escaped by the caller)
  local name="$1" run_cmd="$2" time="$3"
  local taskname="session-vault ${name}"
  local cmdfile="${INSTALL_DIR}/tasks/${name}.cmd"
  if [ "$DRY_RUN" = 1 ]; then
    log "  [dry-run] task '${taskname}' daily ${time} -> ${cmdfile} runs: ${run_cmd}"
    return 0
  fi
  mkdir -p "${INSTALL_DIR}/tasks" || fail_exit "create tasks dir"
  # Put the SDK bin + local bin/ on PATH inside bash (a scheduled login shell does not carry them),
  # then run the job. All quoting (spaces, apostrophes, &) is handled by the win-schtasks helpers.
  local payload
  payload="$(vault_win_bash_payload "$PATH_VALUE" "$run_cmd")"
  vault_win_cmd_body "$BASH_EXE" "$GCLOUD_CONFIG" "${CLOUDSDK_PYTHON:-}" "$payload" > "$cmdfile" \
    || fail_exit "write ${cmdfile}"
  # // (not /) so Git Bash passes literal schtasks flags; /TR value is double-quoted for spaces.
  schtasks //Create //F //SC DAILY //ST "$time" //TN "$taskname" //TR "$(vault_win_tr_arg "$cmdfile")" >/dev/null 2>&1 \
    || log "  (note: schtasks could not register '${taskname}'; register '${cmdfile}' manually)"
  log "  task '${taskname}' daily ${time}"
}

install_schedulers_windows() {
  step "Scheduler (Task Scheduler)"
  if [ "$DRY_RUN" = 0 ]; then
    command -v vault_win_cmd_body >/dev/null 2>&1 \
      || fail_exit "Windows scheduler helpers unavailable (lib/win-schtasks.sh did not load)"
  fi
  BASH_EXE="$(detect_bash_exe)"
  render_win_task flush   "python3 $(vault_sq "${INSTALL_DIR}/vault-flush-offsets.py")"    11:30
  render_win_task bq-sync "bash $(vault_sq "${INSTALL_DIR}/sync-transcripts-to-bq.sh")"    12:00
  [ "${VAULT_BACKUP_ENABLED:-0}" = "1" ] \
    && render_win_task backup "python3 $(vault_sq "${INSTALL_DIR}/backup-transcripts-to-gcs.py")" 12:30
  log "  (no 15s heartbeat on Windows; the daily jobs cover the rest)"
  return 0
}

verify() {
  step "Verify"
  if [ "$DRY_RUN" = 1 ]; then log "  [dry-run] would run a probe query as the vault SA"; return; fi
  if env -u CLOUDSDK_AUTH_ACCESS_TOKEN CLOUDSDK_CONFIG="$GCLOUD_CONFIG" bq --project_id="$PROJECT" query --nouse_legacy_sql --format=csv \
       "SELECT COUNT(*) FROM \`${PROJECT}.${DATASET}.messages\`" >/dev/null 2>&1; then
    log "  BigQuery reachable as the vault SA."
  else
    log "  Probe query FAILED. IAM can take ~1 min to propagate - wait and re-run setup-vault.sh (idempotent)."
    exit 1
  fi
}

# The read-probe above confirms the SA can reach BigQuery; it does NOT prove the WRITE path works.
# Push one row through each real hook (prompt + Stop) and confirm both land, so a broken insert path fails
# HERE instead of the install looking done while logging nothing. This checks the hook's write
# path, not that settings.json wires the hook into Claude Code (merge-hooks handles that).
self_test() {
  step "Install self-test (write one row through each real hook)"
  if [ "$DRY_RUN" = 1 ]; then
    log "  [dry-run] would push one row through the prompt hook and one through the Stop hook, and confirm both land"
    return 0
  fi
  # Fail CLOSED: a missing self-test capability on a real run is the exact silent-success this
  # step exists to prevent, so stop rather than report "installed" without proving the write path.
  command -v vault_self_test >/dev/null 2>&1 \
    || fail_exit "self-test unavailable (lib/vault-selftest.sh did not load)"
  # Run the hooks with the PATH the scheduler gives the background jobs, not this shell's, so a
  # gcloud/bq that only this terminal finds fails here (issue #957). Windows: the bare PATH Claude
  # Code starts the hooks with; each hook adds its own bin/ and the saved Cloud SDK folder.
  local hook_path="$PATH_VALUE"
  [ "$OS_CLASS" = "windows" ] && hook_path="/usr/bin:/bin"
  VAULT_SELFTEST_PATH="$hook_path" \
    vault_self_test "${INSTALL_DIR}/bq-log-prompt.sh" "${INSTALL_DIR}/bq-log-response.sh" || exit 1
}

# Refresh the gcloud login once, up front, so a session-control reauth prompt comes here, at a
# known point, and not part-way through the bq steps (where a half-done step then fails).
fresh_login() {
  step "gcloud login"
  if [ "$DRY_RUN" = 1 ]; then log "  [dry-run] would refresh the gcloud login (answer any reauth prompt)"; return; fi
  gcloud auth print-access-token >/dev/null \
    || fail_exit "refresh the gcloud login (run 'gcloud auth login', then re-run)"
  log "  gcloud login OK"
}

# --- run ------------------------------------------------------------------
fresh_login
pin_cloudsdk_python
record_cloudsdk_bin
ensure_dataset
step "BigQuery tables"
ensure_table messages messages.schema.json
[ "${VAULT_HEARTBEAT_ENABLED:-0}" = "1" ] && ensure_table session_heartbeat session_heartbeat.schema.json
ensure_sa
grant_bq_iam
ensure_key_and_activate
ensure_bucket
install_scripts
install_hooks
case "$OS_CLASS" in
  macos)   install_schedulers_mac ;;
  windows) install_schedulers_windows ;;
  *)       install_schedulers_linux ;;
esac
verify
self_test

step "Done"
if [ "$DRY_RUN" = 1 ]; then
  log "Dry-run complete. No changes were made. Re-run without --dry-run to apply."
else
  log "session-vault installed. New Claude Code sessions now log to ${PROJECT}.${DATASET}.messages."
  log "Uninstall any time with: ${INSTALL_DIR}/uninstall-vault.sh"
fi
