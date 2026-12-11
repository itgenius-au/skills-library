#!/usr/bin/env bash
# session-scan.sh - deterministic deep-scan entrypoint for session-wrap done mode.
#
# Resolves worktree identity + the recency window from git and settings, then calls
# the stdlib Python core (session_scan.py) which does the discovery, stitch, noise
# filtering, and digest. Prints a bounded evidence digest and a DEEP_CANDIDATES line.
#
# Degrades cleanly at runtime (missing python3 / projects dir -> one NOTE + an empty
# digest, exit 0) so it can never break a wrap. `--self-test` is the exception: it is
# a hard gate and exits non-zero on any control failure or a missing dependency.
#
# Invoke from SKILL.md as:  bash "$SKILL_DIR/scripts/session-scan.sh"
# (`bash` explicitly, so a lost +x bit in the plugin cache does not break it.)

set -uo pipefail

# Self-locate, robust to symlinks and a lost +x bit.
DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
CORE="$DIR/session_scan.py"

# Pick a Python that actually runs. On Windows, `python3` is often only the
# Microsoft Store stub (it exists but prints "Python was not found"), and the
# real interpreter is `python`. SESSION_SCAN_PYTHON overrides the search.
PY=""
for cand in ${SESSION_SCAN_PYTHON:-} python3 python; do
  if command -v "$cand" >/dev/null 2>&1 && "$cand" -c 'import sys; sys.exit(sys.version_info < (3, 8))' >/dev/null 2>&1; then
    PY="$cand"
    break
  fi
done
# Neither runs (both can be the stub): try the shared resolver beside dev-deploy-safely if present.
RESOLVER="$DIR/../../dev-deploy-safely/scripts/_find-python.sh"
if [ -z "$PY" ] && [ -f "$RESOLVER" ]; then
  # shellcheck source=/dev/null
  . "$RESOLVER" && itg_find_python \
    && "$ITG_PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 8))' >/dev/null 2>&1 \
    && PY="$ITG_PYTHON"
fi

# --- self-test: hard gate ---------------------------------------------------
if [ "${1:-}" = "--self-test" ]; then
  if [ -z "$PY" ]; then
    echo "SELF-TEST FAILED: no working python3 or python found" >&2
    exit 1
  fi
  "$PY" "$CORE" --self-test
  exit $?
fi

# --- runtime: degrade, never break the wrap --------------------------------
if [ -z "$PY" ]; then
  echo "NOTE python3 unavailable; deep scan skipped"
  echo "DEEP_CANDIDATES=0"
  exit 0
fi

PROJECTS_DIR="${SESSION_SCAN_PROJECTS_DIR:-$HOME/.claude/projects}"
SESSIONS_DIR="${SESSION_SCAN_SESSIONS_DIR:-$HOME/.claude/sessions}"
if [ ! -d "$PROJECTS_DIR" ]; then
  echo "NOTE no projects dir at $PROJECTS_DIR; deep scan skipped"
  echo "DEEP_CANDIDATES=0"
  exit 0
fi

# Worktree identity. Empty branch = detached HEAD (the core handles it).
WT_PATH="$(git rev-parse --show-toplevel 2>/dev/null || true)"
WT_BRANCH="$(git branch --show-current 2>/dev/null || true)"
# Not in a git work tree: WT_PATH stays empty and the core runs in session-id mode
# (only the CLAUDE_CODE_SESSION_ID transcript), or prints a skip NOTE without an id.

# Main checkout of THIS repo (a worktree resolves to its primary checkout).
COMMON_DIR="$(git rev-parse --git-common-dir 2>/dev/null || true)"
MAIN_PATH=""
if [ -n "$COMMON_DIR" ]; then
  MAIN_PATH="$(cd "$(dirname "$COMMON_DIR")" 2>/dev/null && pwd -P || true)"
fi

# Optional parent root. A session may start in a parent folder and enter a nested repo's
# worktree. Set SESSION_SCAN_PARENT_PATH to that parent folder to also read its transcript
# folder. Empty is always safe (the parent folder is simply not added).
PARENT_PATH="${SESSION_SCAN_PARENT_PATH:-}"

# Every place this repo's sessions may have run from: the current directory, the worktree
# toplevel and each entry of the repo's worktree list (a session started in one worktree and
# moved on to another keeps its transcripts under the folder it started in). The core turns
# each path into its Claude Code project-folder slug and only opens folders that exist, so no
# unrelated project is scanned. cygpath -m turns Git Bash /c/x paths into C:/x so the slug
# matches the folder Claude Code made (C--x) on Windows.
to_native() {
  if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1" 2>/dev/null || printf '%s' "$1"
  else printf '%s' "$1"; fi
}
EXTRA_ARGS=()
add_extra() { if [ -n "$1" ]; then EXTRA_ARGS+=(--extra-path "$1"); fi; return 0; }
if [ -n "$WT_PATH" ]; then
  add_extra "$(to_native "$(pwd -P 2>/dev/null || pwd)")"
  add_extra "$WT_PATH"
  # From the main checkout the path sits in every sibling worktree's transcripts too, so do
  # not read the siblings' folders in full: the session id (or the main slug) is enough there.
  if [ "$(to_native "$WT_PATH")" != "$(to_native "$MAIN_PATH")" ]; then
    WT_LIST="$(git worktree list --porcelain 2>/dev/null || true)"
    while IFS= read -r line; do
      case "$line" in "worktree "*) add_extra "${line#worktree }" ;; esac
    done <<EOF_WT_LIST
$WT_LIST
EOF_WT_LIST
  fi
fi

# Recency window from the live cleanupPeriodDays (fallback >= 365).
RECENCY=365
if command -v jq >/dev/null 2>&1 && [ -f "$HOME/.claude/settings.json" ]; then
  v="$(jq -r '.cleanupPeriodDays // empty' "$HOME/.claude/settings.json" 2>/dev/null || true)"
  case "$v" in
    ''|*[!0-9]*) : ;;                       # unset / non-numeric -> keep 365
    *) [ "$v" -gt "$RECENCY" ] && RECENCY="$v" ;;
  esac
fi

"$PY" "$CORE" \
  --wt-path "$WT_PATH" \
  --wt-branch "$WT_BRANCH" \
  --main-path "$(to_native "$MAIN_PATH")" \
  --parent-path "$(to_native "$PARENT_PATH")" \
  --projects-dir "$PROJECTS_DIR" \
  --sessions-dir "$SESSIONS_DIR" \
  --recency-days "$RECENCY" \
  ${EXTRA_ARGS[@]+"${EXTRA_ARGS[@]}"} \
  || { echo "NOTE deep scan core errored; skipped"; echo "DEEP_CANDIDATES=0"; }
