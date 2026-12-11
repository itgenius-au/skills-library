#!/usr/bin/env bash
# Tests scripts/gate-merge.sh with a stub merge gate and a stub gh: the merge runs only
# on a green gate and only for the gated commit, a behind branch is updated (up to 3 times) and gated again,
# and the result is MERGED or a STOP. Offline: no network, no real gh.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
SCRIPT="$(cd "$HERE/.." && pwd)/gate-merge.sh"

T=$(mktemp -d -t gate-merge.XXXXXX)
trap 'rm -rf "$T"' EXIT
FAILS=0
ok()  { echo "PASS: $1"; }
bad() { echo "FAIL: $1"; FAILS=$((FAILS + 1)); }

SHA=1234567890abcdef1234567890abcdef12345678
# Stub gate: reads one scripted outcome per call from $GATE_PLAN (green | behind | red).
cat > "$T/gate" <<'EOF'
#!/usr/bin/env bash
echo "gate $*" >> "$CALLS"
n=$(cat "$T_DIR/gate_n" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "$T_DIR/gate_n"
outcome=$(sed -n "${n}p" "$GATE_PLAN")
case "$outcome" in
  green) echo "GREEN: every check succeeded" >&2; echo "$GATE_SHA"; exit 0 ;;
  nochecks) echo "GREEN: no checks configured on o/r; base requires none ($GATE_SHA)" >&2; echo "$GATE_SHA"; exit 0 ;;
  allownone) echo "GREEN: this PR has no checks, and o/r has no CI workflows or required checks (--allow-none)" >&2; echo "$GATE_SHA"; exit 0 ;;
  neutral) echo "GREEN: every check succeeded" >&2; echo "  Claude Code Review: NEUTRAL, not a required check, counted as passed https://x" >&2; echo "$GATE_SHA"; exit 0 ;;
  behind) echo "STOP:   the base branch requires up-to-date branches: run \`gh pr update-branch\`, then gate again and merge the new head" >&2; exit 4 ;;
  network) echo "STOP: NETWORK: gh pr view 42 failed 5 times: dial tcp 127.0.0.1:443: i/o timeout; checks not read" >&2; exit 5 ;;
  nopython) echo "STOP: NO PYTHON: no working Python 3 (tried python3, python and py -3; on Windows python3 is often the Microsoft Store stub). Install Python 3 or set PYTHON_BIN to its path; checks not read" >&2; exit 4 ;;
  *) echo "RED: plugin-checks FAILURE" >&2; exit 1 ;;
esac
EOF
# Stub gh: records calls; `pr view --json mergeStateStatus` prints the next line of $MSS_PLAN
# (CLEAN when the plan runs out); `pr view --json state` prints $GH_STATE. The base-branch
# check-runs lookup runs the script's own --jq filter over $BASE_RUNS (page 1) and, only with
# --paginate, $BASE_PAGE2; it fails when $BASE_LOOKUP_FAIL is set.
cat > "$T/gh" <<'EOF'
#!/usr/bin/env bash
echo "gh $*" >> "$CALLS"
case "$*" in
  *"--hostname github.com -X PUT repos/o/r/pulls/42/merge"*)
    : > "$T_DIR/put_done"
    [ -z "${REST_ERR:-}" ] || { echo "$REST_ERR" >&2; exit 1; }
    echo true ;;
  *"api --hostname github.com repos/o/r/pulls/42 "*)
    [ -z "${REST_GONE_AFTER_PUT:-}" ] || [ ! -e "$T_DIR/put_done" ] || exit 1
    if [ -n "${REST_PR_AFTER:-}" ] && [ -e "$T_DIR/put_done" ]; then echo "$REST_PR_AFTER"; else echo "${REST_PR:-}"; fi ;;
  *"repos/o/r/issues/42/comments"*)
    [ -z "${COMMENTS_NET:-}" ] || { echo "dial tcp 127.0.0.1:443: i/o timeout" >&2; exit 1; }
    [ -z "${COMMENTS_FAIL:-}" ] || { echo "HTTP 404: Not Found" >&2; exit 1; }
    q=""
    while [ "$#" -gt 0 ]; do case "$1" in --jq) q="$2"; shift ;; esac; shift; done
    printf '%s' "${COMMENTS:-[]}" | jq -r "$q" ;;
  *baseRefName*) echo "${PR_URL_STUB:-https://github.com/o/r/pull/42} main" ;;
  *"commits/main --jq .sha"*)
    [ -z "${BASE_SHA_NET:-}" ] || { echo "dial tcp 127.0.0.1:443: i/o timeout" >&2; exit 1; }
    echo "${BASE_SHA:-cccccccccccccccccccccccccccccccccccccccc}" ;;
  *"actions/runs"*)
    [ -z "${BASE_WF_NET:-}" ] || { echo "dial tcp 127.0.0.1:443: i/o timeout" >&2; exit 1; }
    q="" paginate=""
    while [ "$#" -gt 0 ]; do case "$1" in --jq) q="$2"; shift ;; --paginate) paginate=1 ;; esac; shift; done
    printf '%s' "${BASE_WF:-"{\"workflow_runs\":[]}"}" | jq -r "$q"
    [ -z "$paginate" ] || [ -z "${BASE_WF_PAGE2:-}" ] || printf '%s' "$BASE_WF_PAGE2" | jq -r "$q" ;;
  *update-branch*) [ -z "${UB_NET:-}" ] || { echo "dial tcp 127.0.0.1:443: i/o timeout" >&2; exit 1; } ;;
  *check-runs*)
    [ -z "${BASE_NET:-}" ] || { echo "error connecting to api.github.com" >&2; exit 1; }
    [ -z "${BASE_LOOKUP_FAIL:-}" ] || exit 1
    q="" paginate=""
    while [ "$#" -gt 0 ]; do
      case "$1" in --jq) q="$2"; shift ;; --paginate) paginate=1 ;; esac; shift
    done
    printf '%s' "${BASE_RUNS:-"{\"check_runs\":[]}"}" | jq -r "$q"
    [ -z "$paginate" ] || [ -z "${BASE_PAGE2:-}" ] || printf '%s' "$BASE_PAGE2" | jq -r "$q" ;;
  *check-suites*)
    [ -z "${SUITE_LOOKUP_FAIL:-}" ] || exit 1
    q=""
    while [ "$#" -gt 0 ]; do case "$1" in --jq) q="$2"; shift ;; esac; shift; done
    printf '%s' "${BASE_SUITES:-"{\"check_suites\":[]}"}" | jq -r "$q" ;;
  *mergeStateStatus*)
    n=$(cat "$T_DIR/mss_n" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "$T_DIR/mss_n"
    s=$(sed -n "${n}p" "$MSS_PLAN" 2>/dev/null); echo "${s:-CLEAN}" ;;
  *"pr merge"*)
    n=$(cat "$T_DIR/merge_n" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "$T_DIR/merge_n"
    [ -z "${MERGE_FAIL:-}" ] || [ "$n" -gt "${MERGE_FAIL_TIMES:-99}" ] || { e="${MERGE_ERR:-the base branch policy prohibits the merge}"; [ "$n" = 1 ] || e="${MERGE_ERR2:-$e}"; echo "$e" >&2; exit 1; } ;;
  *"pr view"*)
    if [ -n "${STATE_PLAN:-}" ]; then
      read -r -a plan <<< "$STATE_PLAN"
      m=$(cat "$T_DIR/merge_n" 2>/dev/null || echo 1); s=${plan[$((m - 1))]:-FAIL}
      [ "$s" != FAIL ] || { echo "dial tcp 127.0.0.1:443: i/o timeout" >&2; exit 1; }
      echo "$s ${HEAD_STUB:-}"; exit 0
    fi
    [ -z "${STATE_NET:-}" ] || { echo "dial tcp 127.0.0.1:443: i/o timeout" >&2; exit 1; }
    echo "$GH_STATE ${HEAD_STUB:-}" ;;
esac
exit 0
EOF
# Stub Codex wait: prints the outcome named by $CODEX_RESULT (clean | findings | timeout | usage).
cat > "$T/codexwait" <<'EOF'
#!/usr/bin/env bash
echo "codexwait $*" >> "$CALLS"
case "${CODEX_RESULT:-clean}" in
  clean) echo "COMPLETED $GATE_SHA findings=false"; exit 0 ;;
  findings) echo "COMPLETED $GATE_SHA findings=true"; echo "scripts/x.sh:3 P1 Badge the guard skips a failed read"; exit 0 ;;
  crlf) printf 'COMPLETED %s findings=false\r\n' "$GATE_SHA"; exit 0 ;;
  odd) echo "something else"; exit 0 ;;
  timeout) echo "TIMEOUT: no completed Codex review of $GATE_SHA on o/r#42 after 15 minute(s)"; exit 1 ;;
  *) echo "usage: codex-pr-review-wait.sh" >&2; exit 4 ;;
esac
EOF
chmod +x "$T/gate" "$T/gh" "$T/codexwait"
export GATE_MERGE_CODEX_WAIT="$T/codexwait"

run() {  # run <plan lines...>; sets OUT, RC (NO_ADMIN=1 runs without --admin)
  local admin="--admin"; [ -z "${NO_ADMIN:-}" ] || admin=""
  rm -f "$T/calls" "$T/gate_n" "$T/mss_n" "$T/merge_n" "$T/put_done"
  printf '%s\n' "$@" > "$T/plan"
  printf '%s\n' "${MSS:-}" | tr ' ' '\n' > "$T/mss"
  OUT=$(env CALLS="$T/calls" T_DIR="$T" GATE_PLAN="$T/plan" GATE_SHA="$SHA" GH_STATE="${GH_STATE:-MERGED}" \
        MSS_PLAN="$T/mss" GATE_MERGE_POLL_S=0 GATE_MERGE_NET_SLEEP=0 \
        GATE_MERGE_GATE="$T/gate" GATE_MERGE_GH="$T/gh" bash "$SCRIPT" 42 --repo o/r ${admin:+"$admin"} ${EXTRA:+"$EXTRA"} 2>&1)
  RC=$?
}
calls() { cat "$T/calls" 2>/dev/null; }

run green
if [ "$RC" = 0 ] && calls | grep -q "gh pr merge 42 --repo o/r --squash --match-head-commit $SHA --admin" \
   && printf '%s' "$OUT" | grep -q "MERGED"; then
  ok "green: merges only the gated commit, reports MERGED"
else
  bad "green: rc=$RC calls=$(calls) out=$OUT"
fi

# A caller that proved one head (dev-auto-build's ships-nothing merge) pins it: a push between the
# proof and the gate must stop, not merge the new head.
export GATE_MERGE_EXPECT_HEAD=feedfacefeedfacefeedfacefeedfacefeedface
run green
if [ "$RC" = 1 ] && ! calls | grep -q "gh pr merge" && printf '%s' "$OUT" | grep -q "head moved after the proof"; then
  ok "expected head differs: stops, no merge"
else
  bad "expected head differs: rc=$RC calls=$(calls) out=$OUT"
fi
export GATE_MERGE_EXPECT_HEAD="$SHA"
run green
if [ "$RC" = 0 ] && calls | grep -q "gh pr merge 42 --repo o/r --squash --match-head-commit $SHA"; then
  ok "expected head matches: merges"
else
  bad "expected head matches: rc=$RC calls=$(calls) out=$OUT"
fi
# A short or upper-case SHA can never equal the gate's full head: refuse it before any gate run.
export GATE_MERGE_EXPECT_HEAD=1234567
run green
if [ "$RC" = 4 ] && ! calls | grep -q "^gate " && printf '%s' "$OUT" | grep -q "full 40-character"; then
  ok "short expected head: usage stop before the gate"
else
  bad "short expected head: rc=$RC calls=$(calls) out=$OUT"
fi
unset GATE_MERGE_EXPECT_HEAD

run behind green
if [ "$RC" = 0 ] && calls | grep -q "gh pr update-branch 42 --repo o/r" \
   && [ "$(calls | grep -c '^gate ')" = 2 ] && calls | grep -q "gh pr merge"; then
  ok "behind once: updates the branch, gates again, merges"
else
  bad "behind once: rc=$RC calls=$(calls)"
fi

# GitHub needs a moment after `update-branch`: it reports BEHIND / UNKNOWN before CLEAN. The script
# must wait for that before it gates again (seen 2026-10-12 on PR 439: the re-gate ran at once).
MSS="BEHIND UNKNOWN CLEAN" run behind green
if [ "$RC" = 0 ] && [ "$(calls | grep -c 'mergeStateStatus')" = 3 ] \
   && calls | awk '/update-branch/{u=NR} /mergeStateStatus/{m=NR} /^gate /{g=NR} END{exit !(u<m && m<g)}'; then
  ok "after the update: waits until GitHub stops reporting BEHIND, then gates again"
else
  bad "wait after update: rc=$RC calls=$(calls)"
fi

# A busy main moves again while the restarted checks run (seen 2026-10-15 on PR 585).
run behind behind behind green
if [ "$RC" = 0 ] && [ "$(calls | grep -c 'update-branch')" = 3 ] && [ "$(calls | grep -c '^gate ')" = 4 ] \
   && calls | grep -q "gh pr merge"; then
  ok "behind three times: three updates, then merges"
else
  bad "behind three times: rc=$RC calls=$(calls)"
fi

run behind behind behind behind green
if [ "$RC" != 0 ] && ! calls | grep -q "gh pr merge" && [ "$(calls | grep -c 'update-branch')" = 3 ] \
   && printf '%s' "$OUT" | grep -q "kept moving"; then
  ok "behind past the cap: three updates only, no merge, STOP"
else
  bad "behind past the cap: rc=$RC calls=$(calls) out=$OUT"
fi

run behind red
if [ "$RC" != 0 ] && ! calls | grep -q "gh pr merge" && [ "$(calls | grep -c 'update-branch')" = 1 ] \
   && printf '%s' "$OUT" | grep -q "not green after the update"; then
  ok "red after an update: no further update, no merge, STOP"
else
  bad "red after update: rc=$RC calls=$(calls) out=$OUT"
fi

run red
if [ "$RC" != 0 ] && ! calls | grep -q "gh pr merge" && ! calls | grep -q "update-branch" \
   && printf '%s' "$OUT" | grep -q "STOP"; then
  ok "red: no update, no merge, STOP"
else
  bad "red: rc=$RC calls=$(calls) out=$OUT"
fi

# Strict up-to-date checks are off on the base branch: a PR can be green against an
# older main and still land on a main that has since gone red. Check the base right before the merge.
runs() {  # runs <name>=<conclusion>...: a check-runs page; "null" = still running
  local out="" r c
  for r in "$@"; do
    c=${r#*=}; [ "$c" = null ] || c="\"$c\""
    out="$out${out:+,}{\"name\":\"${r%%=*}\",\"conclusion\":$c}"
  done
  printf '{"check_runs":[%s]}' "$out"
}
RED_MAIN=$(runs lint=success plugin-checks=failure)

BASE_RUNS="$RED_MAIN" run green
if [ "$RC" != 0 ] && ! calls | grep -q "gh pr merge" \
   && calls | grep -q "repos/o/r/commits/cccccccccccccccccccccccccccccccccccccccc/check-runs" \
   && printf '%s' "$OUT" | grep -q "STOP: the base branch main is red (plugin-checks)"; then
  ok "red base: no merge, STOP names the failed check"
else
  bad "red base: rc=$RC calls=$(calls) out=$OUT"
fi

for c in timed_out startup_failure; do
  BASE_RUNS=$(runs plugin-checks="$c") run green
  if [ "$RC" != 0 ] && ! calls | grep -q "gh pr merge"; then ok "base check $c: red, no merge"
  else bad "base check $c: rc=$RC out=$OUT"; fi
done

for c in success cancelled null; do
  BASE_RUNS=$(runs plugin-checks="$c") run green
  if [ "$RC" = 0 ] && calls | grep -q "gh pr merge"; then ok "base check $c: not red, merges"
  else bad "base check $c: rc=$RC out=$OUT"; fi
done

BASE_RUNS=$(runs lint=success) BASE_PAGE2=$(runs plugin-checks=failure) run green
if [ "$RC" != 0 ] && ! calls | grep -q "gh pr merge" && printf '%s' "$OUT" | grep -q "red (plugin-checks)"; then
  ok "failed check on page 2: red, no merge"
else
  bad "page 2: rc=$RC calls=$(calls) out=$OUT"
fi

BASE_RUNS=$(runs a=failure b=timed_out) BASE_PAGE2=$(runs a=failure) run green
if printf '%s' "$OUT" | grep -q "red (a, b)"; then ok "several failed checks: each named once"
else bad "several failed: out=$OUT"; fi

# A workflow that fails before it starts a job (an invalid workflow file, a startup failure)
# leaves no failed check run, only a failed check suite.
suites() {  # suites <app>=<conclusion>...; "null" = not run
  local out="" r c
  for r in "$@"; do
    c=${r#*=}; [ "$c" = null ] || c="\"$c\""
    out="$out${out:+,}{\"app\":{\"name\":\"${r%%=*}\"},\"conclusion\":$c}"
  done
  printf '{"check_suites":[%s]}' "$out"
}

BASE_SUITES=$(suites "Travis CI=null" "GitHub Actions=startup_failure") run green
if [ "$RC" != 0 ] && ! calls | grep -q "gh pr merge" && calls | grep -q "repos/o/r/commits/cccccccccccccccccccccccccccccccccccccccc/check-suites" \
   && printf '%s' "$OUT" | grep -q "red (GitHub Actions)"; then
  ok "failed check suite with no check run: red, no merge"
else
  bad "suite only: rc=$RC calls=$(calls) out=$OUT"
fi

BASE_SUITES=$(suites "Travis CI=null" "GitHub Actions=success") run green
if [ "$RC" = 0 ] && calls | grep -q "gh pr merge"; then ok "suites never run or green: merges"
else bad "suites green: rc=$RC out=$OUT"; fi

SUITE_LOOKUP_FAIL=1 run green
if [ "$RC" = 0 ] && calls | grep -q "gh pr merge" \
   && printf '%s' "$OUT" | grep -q "could not read the checks of the base branch"; then
  ok "suite lookup fails: warns, still merges"
else
  bad "suite lookup fail: rc=$RC out=$OUT"
fi

BASE_RUNS="$RED_MAIN" EXTRA="--allow-red-base" run green
if [ "$RC" = 0 ] && calls | grep -q "gh pr merge 42 --repo o/r --squash --match-head-commit $SHA --admin" \
   && printf '%s' "$OUT" | grep -q "allowed by --allow-red-base"; then
  ok "red base with --allow-red-base: merges, says why"
else
  bad "allow red base: rc=$RC calls=$(calls) out=$OUT"
fi

run green
if calls | awk '/^gate /{g=NR} /check-runs/{c=NR} /gh pr merge/{m=NR} END{exit !(g<c && c<m)}'; then
  ok "green base: the base check runs after the gate and before the merge"
else
  bad "base check order: calls=$(calls)"
fi

BASE_LOOKUP_FAIL=1 run green
if [ "$RC" = 0 ] && calls | grep -q "gh pr merge" \
   && printf '%s' "$OUT" | grep -q "could not read the checks of the base branch"; then
  ok "base lookup fails: warns, still merges"
else
  bad "base lookup fail: rc=$RC calls=$(calls) out=$OUT"
fi

MERGE_FAIL=1 NO_ADMIN=1 run green
if [ "$RC" != 0 ] && printf '%s' "$OUT" | grep -q "STOP: gh pr merge refused" \
   && printf '%s' "$OUT" | grep -q "HINT: .*re-run with --admin" \
   && printf '%s' "$OUT" | grep -q "base branch policy prohibits"; then
  ok "policy refusal without --admin: STOP plus the --admin hint, gh error shown"
else
  bad "refused no-admin: rc=$RC out=$OUT"
fi

MERGE_FAIL=1 run green
if [ "$RC" != 0 ] && printf '%s' "$OUT" | grep -q "STOP: gh pr merge refused" \
   && ! printf '%s' "$OUT" | grep -q "HINT:"; then
  ok "merge refused with --admin: STOP, no hint"
else
  bad "refused admin: rc=$RC out=$OUT"
fi

MERGE_FAIL=1 NO_ADMIN=1 MERGE_ERR="Pull request is not mergeable: the merge commit cannot be cleanly created" run green
if [ "$RC" != 0 ] && printf '%s' "$OUT" | grep -q "STOP: gh pr merge refused" \
   && ! printf '%s' "$OUT" | grep -q "HINT:"; then
  ok "conflict refusal without --admin: STOP, no hint"
else
  bad "refused conflict: rc=$RC out=$OUT"
fi

rm -f "$T/calls" "$T/gate_n" "$T/mss_n"; printf 'green\n' > "$T/plan"; : > "$T/mss"
OUT=$(env CALLS="$T/calls" T_DIR="$T" GATE_PLAN="$T/plan" GATE_SHA="$SHA" GH_STATE=MERGED MSS_PLAN="$T/mss" \
      GATE_MERGE_POLL_S=0 MERGE_FAIL=1 GATE_MERGE_GATE="$T/gate" GATE_MERGE_GH="$T/gh" \
      bash "$SCRIPT" 42 --repo o/r 2>/dev/null | tail -n 1)
case "$OUT" in
  "STOP: gh pr merge refused"*) ok "policy refusal: STOP is the last stdout line" ;;
  *) bad "last stdout line: $OUT" ;;
esac

# End to end with the REAL pr-checks-green.sh: a repo with no CI whose base requires no checks.
# Stub gh: NC_RULES = the branch rules JSON ("fail" = the API errors), NC_BRANCH = branch JSON.
cat > "$T/gh_nc" <<'EOF'
#!/usr/bin/env bash
echo "gh $*" >> "$CALLS"
case "$*" in
  *"--json state"*) echo MERGED ;;
  *"--json url,baseRefName"*) echo "https://github.com/o/r/pull/42 main" ;;
  *"--json url,headRefOid"*)
    [ -z "${NC_NET:-}" ] || { echo 'Post "https://api.github.com/graphql": dial tcp 127.0.0.1:443: i/o timeout' >&2; exit 1; }
    printf '{"url":"https://github.com/o/r/pull/42","headRefOid":"%s","baseRefName":"main","mergeStateStatus":"CLEAN","statusCheckRollup":[]}\n' "$GATE_SHA" ;;
  *check-runs*) echo ;;
  *check-suites*) echo ;;
  *"actions/runs"*) echo '{"workflow_runs":[]}' ;;
  *"rules/branches"*) [ "${NC_RULES:-[]}" != fail ] || { echo "HTTP 500: boom" >&2; exit 1; }; echo "${NC_RULES:-[]}" ;;
  *"repos/o/r/branches/main"*) if [ -n "${NC_BRANCH:-}" ]; then echo "$NC_BRANCH"; else echo '{"protection":{"enabled":false}}'; fi ;;
esac
exit 0
EOF
chmod +x "$T/gh_nc"
nc_run() {  # nc_run [wait seconds]; sets OUT, RC; real gate, 2 second limit
  rm -f "$T/calls"
  OUT=$(env CALLS="$T/calls" GATE_SHA="$SHA" GATE_MERGE_GH="$T/gh_nc" PR_CHECKS_GH="$T/gh_nc" \
        PR_CHECKS_INTERVAL=0.2 PR_CHECKS_NONE_SETTLE=0 PR_CHECKS_WAIT_S="${1:-2}" PR_CHECKS_NET_SLEEP=0 \
        bash "$SCRIPT" 42 --repo o/r 2>&1)
  RC=$?
}

nc_run 20
if [ "$RC" = 0 ] && calls | grep -q "gh pr merge 42 --repo o/r --squash --match-head-commit $SHA" \
   && ! calls | grep -q -- "--admin" \
   && printf '%s' "$OUT" | grep -q "GREEN: no checks configured on o/r; base requires none" \
   && printf '%s' "$OUT" | grep -q "MERGED 42"; then
  ok "no checks, base requires none, CLEAN: merges the gated commit, no --admin"
else
  bad "no checks, none required: rc=$RC calls=$(calls) out=$OUT"
fi

NC_RULES='[{"type":"required_status_checks","parameters":{"required_status_checks":[{"context":"build"}]}}]' nc_run
if [ "$RC" != 0 ] && ! calls | grep -q "gh pr merge" && printf '%s' "$OUT" | grep -q "build: REQUIRED, NOT REPORTED YET"; then
  ok "no checks yet but the base requires one: keeps waiting, no merge"
else
  bad "required check missing: rc=$RC calls=$(calls) out=$OUT"
fi

NC_RULES=fail nc_run
if [ "$RC" != 0 ] && ! calls | grep -q "gh pr merge" && printf '%s' "$OUT" | grep -q "rules/branches/main failed"; then
  ok "rules API error: no merge, clear message"
else
  bad "rules API error: rc=$RC calls=$(calls) out=$OUT"
fi

GH_STATE=OPEN run green
if [ "$RC" != 0 ] && printf '%s' "$OUT" | grep -q "STOP"; then ok "merge not confirmed: STOP, non-zero"; else bad "unconfirmed: rc=$RC out=$OUT"; fi

OUT=$(env GATE_MERGE_GATE="$T/gate" GATE_MERGE_GH="$T/gh" bash "$SCRIPT" 2>&1); RC=$?
if [ "$RC" = 4 ]; then ok "no PR argument: usage, exit 4"; else bad "usage rc=$RC"; fi

# Network errors: exit 5, never "checks are not green", never a blind merge.
run network
if [ "$RC" = 5 ] && ! calls | grep -q "gh pr merge" && printf '%s' "$OUT" | grep -q "^STOP: NETWORK" \
   && ! printf '%s' "$OUT" | grep -q "checks are not green"; then
  ok "gate network stop: exit 5, NETWORK, no merge"
else
  bad "gate network stop: rc=$RC calls=$(calls) out=$OUT"
fi

# No working Python for the gate (the Windows Store stub): its own STOP, never "not green", no merge.
run nopython
if [ "$RC" = 1 ] && ! calls | grep -q "gh pr merge" && printf '%s' "$OUT" | grep -q "^STOP: the checks gate found no working Python 3" \
   && ! printf '%s' "$OUT" | grep -q "checks are not green"; then
  ok "gate without Python: says so, exit 1, no merge"
else
  bad "gate without Python: rc=$RC calls=$(calls) out=$OUT"
fi
MERGE_FAIL=1 MERGE_ERR="dial tcp 127.0.0.1:443: i/o timeout" GH_STATE=MERGED run green
if [ "$RC" = 0 ] && printf '%s' "$OUT" | grep -q "^MERGED 42" \
   && [ "$(calls | grep -c "gh pr merge")" = 1 ] \
   && calls | grep -q "gh pr merge 42 --repo o/r --squash --match-head-commit $SHA"; then
  ok "merge call network error, PR is MERGED: reports MERGED"
else
  bad "merge network, merged: rc=$RC out=$OUT"
fi
MERGE_FAIL=1 MERGE_ERR="dial tcp 127.0.0.1:443: i/o timeout" GH_STATE=MERGED EXTRA=--delete-branch run green
if [ "$RC" = 0 ] && printf '%s' "$OUT" | grep -q "check that the head branch was deleted"; then
  ok "merged after a network error with --delete-branch: warns to check the branch"
else
  bad "merge network, delete-branch: rc=$RC out=$OUT"
fi
unset EXTRA
MERGE_FAIL=1 MERGE_ERR="dial tcp 127.0.0.1:443: i/o timeout" GH_STATE=OPEN run green
if [ "$RC" = 5 ] && printf '%s' "$OUT" | grep -q "the PR is 'OPEN', not merged"; then
  ok "merge call network error, PR still OPEN: exit 5"
else
  bad "merge network, open: rc=$RC out=$OUT"
fi
MERGE_FAIL=1 MERGE_ERR="the base branch policy prohibits the merge" GH_STATE=OPEN run green
if [ "$RC" = 1 ] && printf '%s' "$OUT" | grep -q "gh pr merge refused"; then
  ok "a policy refusal is not treated as a network error"
else
  bad "policy refusal: rc=$RC out=$OUT"
fi
STATE_NET=1 run green
if [ "$RC" = 5 ] && printf '%s' "$OUT" | grep -q "state could not be read" \
   && [ "$(calls | grep -c -- '--json state')" = 5 ]; then
  ok "MERGED read-back network error: 5 tries, then exit 5"
else
  bad "state network: rc=$RC calls=$(calls) out=$OUT"
fi
unset STATE_NET MERGE_FAIL MERGE_ERR
BASE_NET=1 run green
if [ "$RC" = 5 ] && ! calls | grep -q "gh pr merge" && printf '%s' "$OUT" | grep -q "reading the checks of the base branch"; then
  ok "base-branch checks unreadable on the network: exit 5, no merge (never skips the red-base check)"
else
  bad "base network: rc=$RC calls=$(calls) out=$OUT"
fi
unset BASE_NET
UB_NET=1 run behind green
if [ "$RC" = 5 ] && ! calls | grep -q "gh pr merge" && printf '%s' "$OUT" | grep -q "update-branch hit a network error" \
   && [ "$(calls | grep -c "update-branch")" = 1 ]; then
  ok "update-branch network error: exit 5, not retried, no merge"
else
  bad "update-branch network: rc=$RC calls=$(calls) out=$OUT"
fi
unset UB_NET
NC_NET=1 nc_run
if [ "$RC" = 5 ] && ! calls | grep -q "gh pr merge" && printf '%s' "$OUT" | grep -q "STOP: NETWORK: gh pr view 42" \
   && printf '%s' "$OUT" | grep -q "^STOP: NETWORK: GitHub could not be reached while gating"; then
  ok "end to end: the real gate's NETWORK stop reaches gate-merge as exit 5"
else
  bad "end to end network: rc=$RC calls=$(calls) out=$OUT"
fi
unset NC_NET


# Transient GitHub errors (2026-11-25, "Pull Requests: major_outage"): gh pr merge failed with these
# two texts and the script called it a refusal.
E502="HTTP 502: 502 Bad Gateway (https://api.github.com/graphql)"
EGQL="GraphQL: Something went wrong while executing your query on 2026-11-25T10:00:00Z. (mergePullRequest)"
merges() { calls | grep -c "gh pr merge 42 --repo o/r --squash --match-head-commit $SHA"; }
for err in "$E502" "$EGQL" "HTTP 500: Internal Server Error" "unexpected end of JSON input" \
           "invalid character '<' looking for beginning of value" "invalid character 'x' after object key:value pair" \
           'Post "https://api.github.com/graphql": EOF' "EOF"; do
  MERGE_FAIL=1 MERGE_ERR="$err" GH_STATE=OPEN run green
  if [ "$RC" = 5 ] && [ "$(merges)" = 3 ] && [ "$(calls | grep -c 'gh pr merge')" = 3 ] \
     && printf '%s' "$OUT" | grep -q "^STOP: NETWORK: transient GitHub error" \
     && printf '%s' "$OUT" | grep "^STOP: NETWORK" | grep -qF "$err" \
     && ! printf '%s' "$OUT" | grep -q "merge refused" && ! calls | grep -q -- "-X PUT"; then
    ok "transient ($err): 3 pinned tries, exit 5 with the raw message"
  else
    bad "transient ($err): rc=$RC calls=$(calls) out=$OUT"
  fi
done
MERGE_FAIL=1 MERGE_FAIL_TIMES=1 MERGE_ERR="$EGQL" GH_STATE=OPEN run green
# The stub's state read stays OPEN after the second merge, so the script must stop on the read-back.
if [ "$(merges)" = 2 ] && printf '%s' "$OUT" | grep -q "the PR state is 'OPEN', not MERGED"; then
  ok "transient once: retries the pinned merge, then confirms the state as usual"
else
  bad "transient once: rc=$RC calls=$(calls) out=$OUT"
fi
MERGE_FAIL=1 MERGE_ERR="$E502" GH_STATE=OPEN REST_PR="open false $SHA" run green
if [ "$RC" = 0 ] && [ "$(merges)" = 3 ] && printf '%s' "$OUT" | grep -q "^MERGED 42" \
   && calls | grep -q -- "api --hostname github.com -X PUT repos/o/r/pulls/42/merge -f merge_method=squash -f sha=$SHA"; then
  ok "GraphQL keeps failing, --admin: REST merge pinned to the gated sha"
else
  bad "rest fallback: rc=$RC calls=$(calls) out=$OUT"
fi
MERGE_FAIL=1 MERGE_ERR="$E502" STATE_NET=1 REST_PR="open false $SHA" run green
if [ "$RC" = 0 ] && [ "$(merges)" = 1 ] && calls | grep -q -- "-X PUT" && printf '%s' "$OUT" | grep -q "^MERGED 42"; then
  ok "state unreadable through gh pr view: no blind gh retry, REST reads and merges"
else
  bad "rest fallback, state unreadable: rc=$RC calls=$(calls) out=$OUT"
fi
EXTRA=--delete-branch MERGE_FAIL=1 MERGE_ERR="$E502" GH_STATE=OPEN REST_PR="open false $SHA" run green
if [ "$RC" = 0 ] && printf '%s' "$OUT" | grep -q "the REST merge does not delete the head branch"; then
  ok "REST merge with --delete-branch: says the branch was not deleted"
else
  bad "rest delete-branch: rc=$RC out=$OUT"
fi
unset EXTRA
MERGE_FAIL=1 MERGE_ERR="$E502" STATE_NET=1 REST_PR="closed true $SHA" run green
if [ "$RC" = 0 ] && ! calls | grep -q -- "-X PUT" && printf '%s' "$OUT" | grep -q "^MERGED 42"; then
  ok "REST says already merged: reports MERGED, no second merge"
else
  bad "rest already merged: rc=$RC calls=$(calls) out=$OUT"
fi
# A REST merge by a ruleset bypass actor skips the rules (a merge queue too) with no flag.
MERGE_FAIL=1 NO_ADMIN=1 MERGE_ERR="$E502" GH_STATE=OPEN REST_PR="open false $SHA" run green
if [ "$RC" = 5 ] && ! calls | grep -q -- "-X PUT"; then ok "without --admin: never a REST merge"
else bad "rest no-admin: rc=$RC calls=$(calls) out=$OUT"; fi
for pr_line in "open false feedfacefeedfacefeedfacefeedfacefeedface" "closed false $SHA"; do
  MERGE_FAIL=1 MERGE_ERR="$E502" GH_STATE=OPEN REST_PR="$pr_line" run green
  if [ "$RC" = 5 ] && ! calls | grep -q -- "-X PUT"; then ok "no REST merge when REST reads '$pr_line'"
  else bad "rest guard '$pr_line': rc=$RC calls=$(calls) out=$OUT"; fi
done
# Try 1 gets a 502 (the merge may have landed), try 2 a refusal text, and the state cannot be read.
MERGE_FAIL=1 MERGE_ERR="$E502" MERGE_ERR2="Pull Request is not mergeable" STATE_PLAN="OPEN FAIL" run green
if [ "$RC" = 5 ] && [ "$(merges)" = 2 ] && printf '%s' "$OUT" | grep -q "an earlier try may have merged" \
   && ! printf '%s' "$OUT" | grep -q "merge refused"; then
  ok "refusal after a transient try, state unreadable: unknown (exit 5), never 'not merged'"
else
  bad "refusal after transient, unreadable: rc=$RC calls=$(calls) out=$OUT"
fi
MERGE_FAIL=1 MERGE_ERR="$E502" MERGE_ERR2="Pull Request is not mergeable" STATE_PLAN="OPEN MERGED" run green
if [ "$RC" = 0 ] && printf '%s' "$OUT" | grep -q "^MERGED 42"; then ok "refusal after a transient try that landed: MERGED"
else bad "refusal after landed try: rc=$RC out=$OUT"; fi
MERGE_FAIL=1 MERGE_ERR="$E502" MERGE_ERR2="Head branch was modified" STATE_PLAN="OPEN OPEN" run green
if [ "$RC" = 1 ] && printf '%s' "$OUT" | grep -q "STOP: gh pr merge refused"; then ok "refusal after a transient try, PR OPEN: STOP refused"
else bad "refusal after transient, open: rc=$RC out=$OUT"; fi
unset MERGE_ERR2 STATE_PLAN
MERGE_FAIL=1 MERGE_ERR="$E502" STATE_NET=1 REST_PR="closed true feedfacefeedfacefeedfacefeedfacefeedface" run green
if [ "$RC" = 1 ] && printf '%s' "$OUT" | grep -q "merged with another head" && ! printf '%s' "$OUT" | grep -q "^MERGED"; then
  ok "REST says merged with another head: STOP, never MERGED at the gated sha"
else bad "other head merged: rc=$RC out=$OUT"; fi
MERGE_FAIL=1 MERGE_ERR="$E502" GH_STATE=OPEN REST_PR="open false $SHA" REST_ERR="gh: Pull Request is not mergeable (HTTP 405)" \
  REST_GONE_AFTER_PUT=1 run green
if [ "$RC" = 5 ] && ! printf '%s' "$OUT" | grep -q "merge refused"; then ok "REST refusal, state unreadable after it: unknown (exit 5)"
else bad "rest refusal unreadable: rc=$RC out=$OUT"; fi
MERGE_FAIL=1 MERGE_ERR="$E502" GH_STATE=OPEN REST_PR="open false $SHA" PR_URL_STUB=https://ghe.example.com/o/r/pull/42 run green
if [ "$RC" = 5 ] && ! calls | grep -q "repos/o/r/pulls/42 "; then ok "another GitHub host: no REST call at all"
else bad "other host: rc=$RC calls=$(calls)"; fi
unset REST_GONE_AFTER_PUT PR_URL_STUB
OTHER=feedfacefeedfacefeedfacefeedfacefeedface
for plan in "MERGED" "OPEN MERGED"; do
  HEAD_STUB=$OTHER MERGE_FAIL=1 MERGE_ERR="$E502" MERGE_ERR2="Pull Request is not mergeable" STATE_PLAN="$plan" run green
  if [ "$RC" = 1 ] && printf '%s' "$OUT" | grep -q "merged with another head" && ! printf '%s' "$OUT" | grep -q "^MERGED"; then
    ok "state reads '$plan' at another head: STOP, never MERGED"
  else bad "state other head '$plan': rc=$RC out=$OUT"; fi
done
unset HEAD_STUB MERGE_ERR2 STATE_PLAN
HEAD_STUB=$OTHER run green
if [ "$RC" = 1 ] && printf '%s' "$OUT" | grep -q "merged with another head" && ! printf '%s' "$OUT" | grep -q "^MERGED"; then
  ok "gh pr merge succeeds but the PR merged at another head: STOP, never MERGED"
else bad "success, other head: rc=$RC out=$OUT"; fi
HEAD_STUB=$SHA run green
if [ "$RC" = 0 ] && printf '%s' "$OUT" | grep -q "^MERGED 42"; then ok "read-back head is the gated sha: MERGED"
else bad "success, gated head: rc=$RC out=$OUT"; fi
unset HEAD_STUB
MERGE_FAIL=1 MERGE_ERR="$E502" GH_STATE=OPEN REST_PR="open false $SHA" REST_ERR="gh: Server Error (HTTP 502)" \
  REST_PR_AFTER="closed true feedfacefeedfacefeedfacefeedfacefeedface" run green
if [ "$RC" = 1 ] && printf '%s' "$OUT" | grep -q "merged with another head"; then ok "REST confirm shows another head: STOP"
else bad "rest confirm other head: rc=$RC out=$OUT"; fi
unset REST_PR_AFTER
MERGE_FAIL=1 MERGE_ERR="$E502" GH_STATE=OPEN REST_PR="open false $SHA" \
  REST_ERR="gh: Head branch was modified. Review and try the merge again. (HTTP 409)" run green
if [ "$RC" = 1 ] && printf '%s' "$OUT" | grep -q "STOP: gh pr merge refused"; then ok "REST refusal: STOP refused, exit 1"
else bad "rest refusal: rc=$RC out=$OUT"; fi
MERGE_FAIL=1 MERGE_ERR="$E502" GH_STATE=OPEN REST_PR="open false $SHA" REST_ERR="gh: Server Error (HTTP 502)" run green
if [ "$RC" = 5 ] && [ "$(calls | grep -c -- '-X PUT')" = 1 ] && printf '%s' "$OUT" | grep -q "^STOP: NETWORK: transient"; then
  ok "REST merge also 502: one try, exit 5"
else bad "rest 502: rc=$RC calls=$(calls) out=$OUT"; fi
MERGE_FAIL=1 MERGE_ERR="Head branch was modified. Review and try the merge again. (mergePullRequest)" GH_STATE=OPEN run green
if [ "$RC" = 1 ] && [ "$(merges)" = 1 ] && printf '%s' "$OUT" | grep -q "STOP: gh pr merge refused" && ! calls | grep -q -- "-X PUT"; then
  ok "a real refusal still STOPs: one try, no REST merge"
else bad "real refusal: rc=$RC calls=$(calls) out=$OUT"; fi
unset MERGE_ERR2 MERGE_FAIL MERGE_ERR MERGE_FAIL_TIMES REST_PR REST_ERR STATE_NET GH_STATE

# A crashed Dependabot updater run on the base commit is not CI (2026-10-28: a Pillow security
# update made main read red as "Dependabot, GitHub Actions" while plugin-checks was green).
DEP_WF='{"workflow_runs":[{"name":"pip in /plugins/x for Pillow - Update #1","event":"dynamic","path":"dynamic/dependabot/dependabot-updates","check_suite_id":111}]}'
DEP_RUN='{"name":"Dependabot","conclusion":"failure","check_suite":{"id":111}}'
DEP_SUITE='{"id":111,"conclusion":"failure","app":{"name":"GitHub Actions"}}'
CI_RUN='{"name":"plugin-checks","conclusion":"failure","check_suite":{"id":222}}'
CI_SUITE='{"id":222,"conclusion":"failure","app":{"name":"GitHub Actions"}}'
BASE_WF="$DEP_WF" BASE_RUNS="{\"check_runs\":[$DEP_RUN]}" BASE_SUITES="{\"check_suites\":[$DEP_SUITE]}" run green
if [ "$RC" = 0 ] && calls | grep -q "gh pr merge" && printf '%s' "$OUT" | grep -q "ignored 1 Dependabot updater run"; then
  ok "a failed Dependabot updater run only: not a red base, merges, says so"
else
  bad "dependabot only: rc=$RC calls=$(calls) out=$OUT"
fi
BASE_WF="$DEP_WF" BASE_RUNS="{\"check_runs\":[$DEP_RUN,$CI_RUN]}" BASE_SUITES="{\"check_suites\":[$DEP_SUITE,$CI_SUITE]}" run green
if [ "$RC" = 1 ] && ! calls | grep -q "gh pr merge" && printf '%s' "$OUT" | grep -q "is red (GitHub Actions, plugin-checks)"; then
  ok "Dependabot updater plus a real CI failure: still red, names only the CI check"
else
  bad "dependabot plus CI: rc=$RC calls=$(calls) out=$OUT"
fi
OTHER_WF='{"workflow_runs":[{"name":"Dependabot","event":"push","path":".github/workflows/dependabot.yml","check_suite_id":111}]}'
BASE_WF="$OTHER_WF" BASE_RUNS="{\"check_runs\":[$DEP_RUN]}" BASE_SUITES="{\"check_suites\":[$DEP_SUITE]}" run green
if [ "$RC" = 1 ] && ! calls | grep -q "gh pr merge"; then
  ok "a repo workflow named Dependabot is CI: a failure stays red"
else
  bad "workflow named Dependabot: rc=$RC calls=$(calls) out=$OUT"
fi
BASE_WF_NET=1 BASE_WF="$DEP_WF" run green
if [ "$RC" = 5 ] && ! calls | grep -q "gh pr merge" && printf '%s' "$OUT" | grep -q "^STOP: NETWORK"; then
  ok "base Actions runs unreadable on the network: exit 5, no merge"
else
  bad "runs network: rc=$RC calls=$(calls) out=$OUT"
fi
unset BASE_WF_NET
PAGE1_WF='{"workflow_runs":[{"name":"CI","event":"push","path":".github/workflows/ci.yml","check_suite_id":333}]}'
BASE_WF="$PAGE1_WF" BASE_WF_PAGE2="$DEP_WF" BASE_RUNS="{\"check_runs\":[$DEP_RUN]}" BASE_SUITES="{\"check_suites\":[$DEP_SUITE]}" run green
if [ "$RC" = 0 ] && calls | grep -q "gh pr merge" && printf '%s' "$OUT" | grep -q "ignored 1 Dependabot updater run"; then
  ok "a Dependabot updater run on page 2 of the Actions runs is still left out"
else
  bad "page 2 updater: rc=$RC calls=$(calls) out=$OUT"
fi
BASE_SHA=dddddddddddddddddddddddddddddddddddddddd run green
if calls | grep -q "commits/dddddddddddddddddddddddddddddddddddddddd/check-runs" \
   && calls | grep -q "commits/dddddddddddddddddddddddddddddddddddddddd/check-suites" \
   && calls | grep -q "actions/runs?head_sha=dddddddddddddddddddddddddddddddddddddddd"; then
  ok "the base checks and runs are read for one commit (the base SHA)"
else
  bad "base sha: calls=$(calls)"
fi
unset BASE_SHA

NOTE_TXT="NOTE: merged with a NEUTRAL optional review; read the comments above and fix real findings in a follow-up PR."
# End to end with the REAL pr-checks-green.sh: it prints the sentinel row that gate-merge.sh greps for,
# so rewording one side without the other turns this test red.
cat > "$T/gh_nr" <<'EOF'
#!/usr/bin/env bash
echo "gh $*" >> "$CALLS"
case "$*" in
  *"--json state"*) echo MERGED ;;
  *"--json url,baseRefName"*) echo "https://github.com/o/r/pull/42 main" ;;
  *"--json url,headRefOid"*)
    printf '{"url":"https://github.com/o/r/pull/42","headRefOid":"%s","baseRefName":"main","mergeStateStatus":"CLEAN","statusCheckRollup":[{"__typename":"CheckRun","name":"plugin-checks","status":"COMPLETED","conclusion":"SUCCESS"},{"__typename":"CheckRun","name":"Claude Code Review","status":"COMPLETED","conclusion":"NEUTRAL","detailsUrl":"https://x"}]}\n' "$GATE_SHA" ;;
  *check-runs*) echo ;;
  *check-suites*) echo ;;
  *"actions/runs"*) echo '{"workflow_runs":[]}' ;;
  *"rules/branches"*) echo '[]' ;;
  *"pulls/42/reviews"*) echo '[]' ;;
  *"pulls/42/comments"*) echo '[]' ;;
  *"repos/o/r/branches/main"*) echo '{"protection":{"enabled":false}}' ;;
esac
exit 0
EOF
chmod +x "$T/gh_nr"
rm -f "$T/calls"
OUT=$(env CALLS="$T/calls" GATE_SHA="$SHA" GATE_MERGE_GH="$T/gh_nr" PR_CHECKS_GH="$T/gh_nr" PR_CHECKS_INTERVAL=0 \
      PR_CHECKS_NET_SLEEP=0 bash "$SCRIPT" 42 --repo o/r 2>&1); RC=$?
if [ "$RC" = 0 ] && printf '%s' "$OUT" | grep -q "no inline comments on this commit" \
   && [ "$(printf '%s\n' "$OUT" | tail -n 2 | head -n 1)" = "MERGED 42 ($SHA)" ] \
   && [ "$(printf '%s\n' "$OUT" | tail -n 1)" = "$NOTE_TXT" ]; then
  ok "real gate, NEUTRAL Claude review: review printed, MERGED, then the NOTE"
else
  bad "real gate neutral: rc=$RC out=$OUT"
fi

# A NEUTRAL optional Claude review that the gate counted as passed: the merge is unchanged, and one
# NOTE follows MERGED on stderr (MERGED stays the last stdout line, the exit code stays 0).
run neutral
if [ "$RC" = 0 ] && calls | grep -q "gh pr merge 42 --repo o/r --squash --match-head-commit $SHA --admin" \
   && [ "$(printf '%s\n' "$OUT" | tail -n 2 | head -n 1)" = "MERGED 42 ($SHA)" ] \
   && [ "$(printf '%s\n' "$OUT" | tail -n 1)" = "$NOTE_TXT" ]; then
  ok "NEUTRAL review counted: merges as before, the NOTE follows MERGED"
else
  bad "neutral: rc=$RC calls=$(calls) out=$OUT"
fi
# MERGED stays the last STDOUT line: the NOTE is on stderr only.
rm -f "$T/gate_n" "$T/mss_n"
OUT_STDOUT=$(env CALLS="$T/calls" T_DIR="$T" GATE_PLAN="$T/plan" GATE_SHA="$SHA" GH_STATE=MERGED MSS_PLAN="$T/mss" \
  GATE_MERGE_POLL_S=0 GATE_MERGE_NET_SLEEP=0 GATE_MERGE_GATE="$T/gate" GATE_MERGE_GH="$T/gh" \
  bash "$SCRIPT" 42 --repo o/r --admin 2>/dev/null)
if [ "$(printf '%s\n' "$OUT_STDOUT" | tail -n 1)" = "MERGED 42 ($SHA)" ] && ! printf '%s' "$OUT_STDOUT" | grep -q "NOTE"; then
  ok "NEUTRAL review counted: the NOTE is not on stdout; MERGED is the last stdout line"
else
  bad "neutral stdout: $OUT_STDOUT"
fi
# The exit code stays the status of the MERGED echo: a closed stdout fails, as it did before the NOTE existed.
for plan in green neutral; do
  rm -f "$T/gate_n" "$T/mss_n"; printf '%s\n' "$plan" > "$T/plan"
  env CALLS="$T/calls" T_DIR="$T" GATE_PLAN="$T/plan" GATE_SHA="$SHA" GH_STATE=MERGED MSS_PLAN="$T/mss" \
    GATE_MERGE_POLL_S=0 GATE_MERGE_NET_SLEEP=0 GATE_MERGE_GATE="$T/gate" GATE_MERGE_GH="$T/gh" \
    bash "$SCRIPT" 42 --repo o/r --admin >&- 2>/dev/null
  rc_closed=$?
  if [ "$rc_closed" != 0 ]; then ok "closed stdout ($plan gate): the exit code is the echo's, not masked"; else bad "closed stdout ($plan gate): rc=$rc_closed"; fi
done
run green
if [ "$RC" = 0 ] && ! printf '%s' "$OUT" | grep -q "NEUTRAL optional review"; then
  ok "all-SUCCESS gate: no NOTE"
else
  bad "green no note: rc=$RC out=$OUT"
fi
MERGE_FAIL=1 run neutral
if [ "$RC" = 1 ] && ! printf '%s' "$OUT" | grep -q "NEUTRAL optional review" && printf '%s' "$OUT" | grep -q "^STOP: gh pr merge refused"; then
  ok "NEUTRAL review but the merge is refused: STOP as before, no NOTE"
else
  bad "neutral refused: rc=$RC out=$OUT"
fi
MERGE_FAIL=1 MERGE_ERR="dial tcp 127.0.0.1:443: i/o timeout" run neutral
if [ "$RC" = 0 ] && printf '%s' "$OUT" | grep -q "^MERGED 42" && printf '%s' "$OUT" | grep -qF "$NOTE_TXT"; then
  ok "NEUTRAL review, merge landed before a network error: MERGED and the NOTE"
else
  bad "neutral net: rc=$RC out=$OUT"
fi

# A repo with no required checks passes the gate at once; the Codex PR review is not a check. When the
# Codex bot has commented on the PR, the gate waits for its review of the gated head before the merge.
BOT='[{"id":7,"user":{"login":"chatgpt-codex-connector[bot]"},"body":"<!-- codex-review-state:v1 {} -->"}]'
HUMAN='[{"id":8,"user":{"login":"someone"},"body":"@codex review"}]'
COMMENTS="$BOT" run nochecks
if [ "$RC" = 0 ] && calls | grep -q "^codexwait 42 --repo o/r --sha $SHA --minutes 15$" \
   && calls | awk '/^codexwait /{w=NR} /pr merge/{m=NR} END{exit !(w && w<m)}' && printf '%s' "$OUT" | grep -q "^MERGED 42"; then
  ok "no checks, Codex bot on the PR, clean review: waits for the gated head, then merges"
else
  bad "no checks clean codex: rc=$RC calls=$(calls) out=$OUT"
fi
COMMENTS="$BOT" CODEX_RESULT=findings run nochecks
if [ "$RC" = 1 ] && ! calls | grep -q "pr merge" && printf '%s' "$OUT" | grep -q "P1 Badge the guard" \
   && printf '%s' "$OUT" | tail -1 | grep -q "^STOP: .*Codex.*not merged"; then
  ok "no checks, Codex review has findings: prints them, STOP, no merge"
else
  bad "no checks codex findings: rc=$RC calls=$(calls) out=$OUT"
fi
COMMENTS="$BOT" CODEX_RESULT=timeout run nochecks
if [ "$RC" = 1 ] && ! calls | grep -q "pr merge" && printf '%s' "$OUT" | tail -1 | grep -q "^STOP: no completed Codex review of $SHA .*not merged"; then
  ok "no checks, Codex review not finished: STOP, no merge"
else
  bad "no checks codex timeout: rc=$RC calls=$(calls) out=$OUT"
fi
COMMENTS="$BOT" CODEX_RESULT=usage run nochecks
if [ "$RC" = 1 ] && calls | grep -q "^codexwait " && ! calls | grep -q "pr merge" \
   && printf '%s' "$OUT" | tail -1 | grep -q "^STOP: no completed Codex review of $SHA (codex-pr-review-wait.sh exit 4)"; then
  ok "no checks, the Codex wait fails to start: STOP, no merge"
else
  bad "no checks codex usage: rc=$RC calls=$(calls) out=$OUT"
fi
COMMENTS="$BOT" CODEX_RESULT=clean run allownone
if [ "$RC" = 0 ] && calls | grep -q "^codexwait " && calls | grep -q "pr merge"; then
  ok "--allow-none pass, Codex bot on the PR: waits too"
else
  bad "allow-none codex: rc=$RC calls=$(calls) out=$OUT"
fi
COMMENTS="$BOT" CODEX_RESULT=crlf run nochecks
if [ "$RC" = 0 ] && calls | grep -q "pr merge"; then
  ok "a clean review with Windows line endings: merges"
else
  bad "codex crlf: rc=$RC calls=$(calls) out=$OUT"
fi
COMMENTS="$BOT" CODEX_RESULT=odd run nochecks
if [ "$RC" = 1 ] && ! calls | grep -q "pr merge" && printf '%s' "$OUT" | tail -1 | grep -q "^STOP: codex-pr-review-wait.sh printed no COMPLETED line"; then
  ok "the Codex wait exits 0 with no COMPLETED line: STOP, not called findings"
else
  bad "codex odd: rc=$RC calls=$(calls) out=$OUT"
fi
COMMENTS="$BOT" PR_URL_STUB=https://github.com/o/r/pull/x run nochecks
if [ "$RC" = 1 ] && ! calls | grep -q "^codexwait " && ! calls | grep -q "pr merge" && printf '%s' "$OUT" | tail -1 | grep -q "^STOP: .*could not be read"; then
  ok "no checks, PR number unreadable from the URL: STOP, no merge"
else
  bad "codex bad url: rc=$RC calls=$(calls) out=$OUT"
fi
COMMENTS="$BOT" PR_URL_STUB=https://ghe.example/o/r/pull/42 run nochecks
if [ "$RC" = 1 ] && ! calls | grep -q "issues/42/comments" && ! calls | grep -q "pr merge" && printf '%s' "$OUT" | tail -1 | grep -q "^STOP: .*could not be read"; then
  ok "no checks, a PR on another host: STOP before any lookup on github.com, no merge"
else
  bad "codex other host: rc=$RC calls=$(calls) out=$OUT"
fi
# The trigger and the result match the real scripts' lines; a reworded line would leave the wait dormant.
# shellcheck disable=SC2016  # literal source text, not expansions
if grep -qF 'echo "GREEN: no checks configured on $repo' "$HERE/../pr-checks-green.sh" \
   && grep -qF 'echo "GREEN: this PR has no checks, and $repo' "$HERE/../pr-checks-green.sh" \
   && grep -qF 'echo "COMPLETED $full findings=$findings"' "$HERE/../codex-pr-review-wait.sh"; then
  ok "the no-checks GREEN lines and the COMPLETED line exist in the real scripts"
else
  bad "the GREEN or COMPLETED line changed in pr-checks-green.sh or codex-pr-review-wait.sh"
fi
COMMENTS="$HUMAN" run nochecks
if [ "$RC" = 0 ] && ! calls | grep -q "^codexwait " && calls | grep -q "pr merge"; then
  ok "no checks and no Codex bot comment: no wait, merges as before"
else
  bad "no checks no bot: rc=$RC calls=$(calls) out=$OUT"
fi
COMMENTS="$BOT" run green
if [ "$RC" = 0 ] && ! calls | grep -q "^codexwait " && ! calls | grep -q "issues/42/comments"; then
  ok "checks green: no Codex wait (the split form covers repos with checks)"
else
  bad "checks green codex: rc=$RC calls=$(calls)"
fi
COMMENTS_FAIL=1 run nochecks
if [ "$RC" = 1 ] && calls | grep -q "issues/42/comments" && ! calls | grep -q "pr merge" \
   && printf '%s' "$OUT" | tail -1 | grep -q "^STOP: .*PR comments could not be read"; then
  ok "no checks, PR comments unreadable: STOP, no merge"
else
  bad "comments unreadable: rc=$RC calls=$(calls) out=$OUT"
fi
COMMENTS_NET=1 run nochecks
if [ "$RC" = 5 ] && ! calls | grep -q "pr merge" && printf '%s' "$OUT" | tail -1 | grep -q "^STOP: NETWORK"; then
  ok "no checks, network error on the PR comments: STOP: NETWORK, no merge"
else
  bad "comments network: rc=$RC calls=$(calls) out=$OUT"
fi

echo ""
if [ "$FAILS" = 0 ]; then echo "gate-merge: PASS"; exit 0; fi
echo "gate-merge: $FAILS FAILED"; exit 1
