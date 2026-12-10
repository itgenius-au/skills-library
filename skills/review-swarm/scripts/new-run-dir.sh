#!/usr/bin/env bash
# new-run-dir.sh - make a unique per-run folder for one review-swarm run and print its path.
#
# usage: new-run-dir.sh <base-dir> [<label>]
#
# One run folder is one review round, so this counts it first: it runs `review_budget.py gate`, which
# finds the build's runbook (REVIEW_BUDGET_FILE, or the one Markdown file this branch added with an
# "Initial budget:" line) and counts a round. Budget spent (exit 3): no folder is made, exit 3, and the panel
# must not run. No runbook found: nothing is counted, as before. (quick_swarm.py counts its own round and
# makes its own run folder, so it does not call this script.)
# The runbook is looked up in the repo of the current folder; when the panel reviews another clone,
# set REVIEW_BUDGET_REPO=<that clone> (or REVIEW_BUDGET_FILE) so the target's budget is the one counted.
#
# <base-dir> is the caller's own scratch folder (created if missing). The run folder is
# <base-dir>/swarm-XXXXXX (mktemp), so two runs at the same time never share
# fable-out.txt, gemini-out.txt, codex-out.txt, refs-before.txt or panel-start.txt.
# Use the printed path as <SCRATCH>, and its basename as the snapshots.sh <slug>.
set -euo pipefail
if [ "$#" -lt 1 ] || [ "$#" -gt 2 ] || [ -z "$1" ]; then
  echo "usage: $(basename "$0") <base-dir> [<label>]" >&2
  exit 2
fi
HERE="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
PY="${PYTHON_BIN:-python3}"
REPO="${REVIEW_BUDGET_REPO:-$(git rev-parse --show-toplevel 2>/dev/null || pwd)}"
rc=0
"$PY" "$HERE/review_budget.py" gate --repo "$REPO" --kind "${REVIEW_BUDGET_KIND:-code}" \
  --label "${2:-review-swarm run}" >&2 || rc=$?
if [ "$rc" -ne 0 ]; then
  echo "new-run-dir: no panel was started (review budget gate exit $rc)" >&2
  exit "$rc"
fi
mkdir -p "$1"
RUN=$(mktemp -d "${1%/}/swarm-XXXXXX")
(cd "$RUN" && pwd -P)  # always absolute: the skill pastes it as a literal path
