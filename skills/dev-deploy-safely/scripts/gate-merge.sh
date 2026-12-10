#!/usr/bin/env bash
# gate-merge.sh: gate a pull request on green checks, merge ONLY the gated commit, confirm MERGED.
#
# Usage: gate-merge.sh <pr> [--repo owner/name] [--admin] [--delete-branch] [--allow-none] [--allow-red-base]
#   <pr>             PR number, URL or branch (as `gh pr view` takes it)
#   --admin          self-merge as a ruleset bypass actor (your own non-deploy PR on a review-gated repo)
#   --delete-branch  delete the head branch after the merge (not from inside a worktree of that repo)
#   --allow-none     pass a PR with no checks, only when its repo has no CI
#   --allow-red-base merge although the base branch is red (only for the PR that fixes it)
#
# It runs pr-checks-green.sh (waits up to 30 minutes, so run this in the background). A PR with no checks
# passes by itself when its base requires none (see pr-checks-green.sh). When that
# gate stops because the base branch moved and requires up-to-date branches, it runs
# `gh pr update-branch` (a merge, never a force-push) and gates again, up to GATE_MERGE_UPDATES
# times (default 3); each update restarts the required checks. Before the merge it reads the checks of the
# base branch's latest commit and stops if one failed (a red base), unless --allow-red-base. Then
# `gh pr merge --squash --match-head-commit <gated sha>`, so a push after the
# gate makes GitHub refuse the merge, and a final `gh pr view --json state` must print MERGED.
# A transient GitHub error on the merge (network, HTTP 5xx, GraphQL "Something went wrong", a broken
# JSON reply) is retried GATE_MERGE_MERGE_TRIES times (default 3), then tried once through the REST
# API, pinned to the same sha (only with --admin: a REST merge by a bypass actor skips the rules).
# A gate that passed with NO checks (a repo with no CI, or none required) does not wait for the Codex PR review,
# which is not a check. So when the Codex bot has commented on the PR, this runs codex-pr-review-wait.sh for the
# gated head (15 minutes; it may post one `@codex review`) and merges only on a completed review with no
# findings. Findings, no finished review or an unreadable comment list: STOP, not merged. A bot that has not
# commented yet when the gate passes (it comments about 10 s after the PR opens; the gate settles 60 s) is missed.
# Prints "MERGED <pr>" on success, "STOP: <why>" otherwise. When the gate counted a NEUTRAL optional
# "Claude Code Review" as passed, it printed that review (stderr) and a NOTE follows MERGED (stderr too).
# GATE_MERGE_EXPECT_HEAD=<full 40-character sha>: stop, unmerged, when the gated head is not that commit
#   (a short sha exits 4; take it from `gh pr view <pr> --json headRefOid --jq .headRefOid`).
# Exit: 0 merged; 1 not merged (red, still behind, red base, merge refused or not confirmed); 4 usage error;
#   5 "STOP: NETWORK": a network or transient GitHub error that retries did not clear (the gate, the
#   merge or the MERGED read-back). It never means a red check or a refusal, but a merge may have
#   landed: check the PR, then run the same command again when GitHub is back.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
GATE="${GATE_MERGE_GATE:-$HERE/pr-checks-green.sh}"
GH="${GATE_MERGE_GH:-gh}"
CODEX_WAIT="${GATE_MERGE_CODEX_WAIT:-$HERE/codex-pr-review-wait.sh}"
NET_TRIES="${GATE_MERGE_NET_TRIES:-5}"
NET_SLEEP="${GATE_MERGE_NET_SLEEP:-15}"
MERGE_TRIES="${GATE_MERGE_MERGE_TRIES:-3}"
# A network error or a transient GitHub error (an outage). Anything else from gh is a real answer.
NET_RE='i/o timeout|TLS handshake timeout|connection reset|connection refused|no such host|unexpected EOF|error connecting to|check your internet connection|context deadline exceeded|Client.Timeout exceeded|HTTP 5[0-9][0-9]|Something went wrong while executing your query|unexpected end of JSON input|invalid character |(^|: )EOF$'

usage() { sed -n '4,9p' "$0" >&2; exit 4; }
GATE_NEUTRAL="" GATE_NOCHECKS=""
pr="" repo_args=() merge_flags=() gate_flags=() allow_red_base=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    --repo) [ "$#" -ge 2 ] || usage; repo_args=(--repo "$2"); shift 2 ;;
    --admin) merge_flags+=(--admin); shift ;;
    --delete-branch) merge_flags+=(--delete-branch); shift ;;
    --allow-none) gate_flags+=(--allow-none); shift ;;
    --allow-red-base) allow_red_base=1; shift ;;
    -h | --help) usage ;;
    -*) echo "unknown option: $1" >&2; usage ;;
    *) [ -z "$pr" ] || usage; pr="$1"; shift ;;
  esac
done
[ -n "$pr" ] || usage
if [ -n "${GATE_MERGE_EXPECT_HEAD:-}" ] && ! [[ "$GATE_MERGE_EXPECT_HEAD" =~ ^[0-9a-f]{40}$ ]]; then
  echo "STOP: GATE_MERGE_EXPECT_HEAD must be a full 40-character lower-case SHA (gh pr view <pr> --json headRefOid --jq .headRefOid)"
  exit 4
fi

GATE_ERR="$(mktemp)"
NET_ERR="$(mktemp)"
trap 'rm -f "$GATE_ERR" "$NET_ERR"' EXIT

# gh_read ARGS...: run a read-only gh call and print its stdout. A network error is retried
# NET_TRIES times, NET_SLEEP seconds apart. Returns 0, 1 (any other error) or 5 (a network error
# on every try). Never used for a write.
gh_read() {
  local n=1 out
  while :; do
    if out=$("$GH" "$@" 2>"$NET_ERR"); then printf '%s\n' "$out"; return 0; fi
    grep -qE "$NET_RE" "$NET_ERR" || return 1
    [ "$n" -lt "$NET_TRIES" ] || return 5
    echo "gate-merge: network error on gh $1 $2, try $n of $NET_TRIES; again in ${NET_SLEEP}s" >&2
    n=$((n + 1))
    sleep "$NET_SLEEP"
  done
}

# net_stop WHAT: a read the merge depends on could not reach GitHub. Nothing was merged.
net_stop() {
  echo "STOP: NETWORK: GitHub could not be reached while $1 ($(head -c 200 "$NET_ERR" | tr '\n' ' ')); not merged. Run this again."
  exit 5
}

gate() {  # gate -> sets SHA and fills GATE_ERR, returns the gate's exit code
  local rc
  SHA=$(bash "$GATE" ${gate_flags[@]+"${gate_flags[@]}"} "$pr" ${repo_args[@]+"${repo_args[@]}"} 2>"$GATE_ERR"); rc=$?
  cat "$GATE_ERR" >&2
  GATE_NEUTRAL="" GATE_NOCHECKS=""
  ! grep -qE '^GREEN: (no checks configured on|this PR has no checks)' "$GATE_ERR" || GATE_NOCHECKS=1
  ! grep -qF 'Claude Code Review: NEUTRAL, not a required check, counted as passed' "$GATE_ERR" || GATE_NEUTRAL=1
  return "$rc"
}

# After `gh pr update-branch`, GitHub takes a few seconds to recompute the merge state and keeps
# reporting BEHIND (or UNKNOWN) meanwhile; gating at once just sees the old state (seen 2026-10-12).
# Wait until it reports anything else, up to about 2 minutes; then the gate decides.
wait_not_behind() {
  local i st
  for i in $(seq 1 "${GATE_MERGE_POLL_TRIES:-24}"); do
    st=$("$GH" pr view "$pr" ${repo_args[@]+"${repo_args[@]}"} --json mergeStateStatus --jq .mergeStateStatus 2>/dev/null)
    case "$st" in '' | BEHIND | UNKNOWN) sleep "${GATE_MERGE_POLL_S:-5}" ;; *) return 0 ;; esac
  done
  echo "gate-merge: GitHub still reports '${st:-nothing}' after the update; gating anyway (attempt $i)" >&2
}

# A busy base branch can move again while the restarted checks run (a base that takes a merge every
# few minutes can beat a single update more than once).
# So a behind branch is updated up to GATE_MERGE_UPDATES times. Only "behind" earns a retry: a red
# or cancelled check stops at once, on any round.
updates=0
max_updates="${GATE_MERGE_UPDATES:-3}"
until gate; do
  gate_rc=$?
  if [ "$gate_rc" -eq 5 ] || grep -q "^STOP: NETWORK" "$GATE_ERR"; then
    echo "STOP: NETWORK: GitHub could not be reached while gating; checks not read; not merged. Run this again."
    exit 5
  fi
  if grep -q "^STOP: NO PYTHON" "$GATE_ERR"; then
    echo "STOP: the checks gate found no working Python 3; checks not read; not merged. Install Python 3 or set PYTHON_BIN to its path."
    exit 1
  fi
  if ! grep -q "requires up-to-date branches" "$GATE_ERR"; then
    if [ "$updates" = 0 ]; then echo "STOP: checks are not green; not merged"
    else echo "STOP: checks are not green after the update; not merged"; fi
    exit 1
  fi
  if [ "$updates" -ge "$max_updates" ]; then
    echo "STOP: the base branch kept moving ($updates updates); not merged. Run this again when main is quieter."
    exit 1
  fi
  updates=$((updates + 1))
  echo "gate-merge: the base branch moved; updating the PR branch ($updates of $max_updates), then gating again" >&2
  if ! ub_err=$("$GH" pr update-branch "$pr" ${repo_args[@]+"${repo_args[@]}"} 2>&1 >&2); then
    [ -z "$ub_err" ] || printf '%s\n' "$ub_err" >&2
    if grep -qE "$NET_RE" <<< "$ub_err"; then
      # A write: never retried blind. The next run gates again from the start.
      echo "STOP: NETWORK: gh pr update-branch hit a network error; not merged. Check the PR, then run this again."
      exit 5
    fi
    echo "STOP: gh pr update-branch failed; not merged"
    exit 1
  fi
  wait_not_behind
done
[ -n "${SHA:-}" ] || { echo "STOP: the gate passed but printed no commit; not merged"; exit 1; }
# A caller that proved one head sets GATE_MERGE_EXPECT_HEAD (dev-auto-build's ships-nothing merge): a
# push between that proof and this gate must not merge.
if [ -n "${GATE_MERGE_EXPECT_HEAD:-}" ] && [ "$SHA" != "$GATE_MERGE_EXPECT_HEAD" ]; then
  echo "STOP: the head moved after the proof ($SHA is not $GATE_MERGE_EXPECT_HEAD); not merged"
  exit 1
fi

# A PR can be green against an older base and still land on a base that has since gone red: with
# "require branches up to date" off, nothing else stops it, and a
# red main run alerts nobody but the merger. Red = a check on the base's latest commit that failed,
# timed out or failed to start; a cancelled or running check is untested, not red. The check suites
# are read too: a workflow that fails before it starts a job (an invalid workflow file) leaves no
# failed check run, only a failed suite. An unreadable base is a warning, not a refusal.
base_info=$(gh_read pr view "$pr" ${repo_args[@]+"${repo_args[@]}"} --json url,baseRefName --jq '.url + " " + .baseRefName')
[ "$?" -ne 5 ] || net_stop "reading the PR's base branch"
base_url=${base_info% *} base=${base_info##* }
IFS=/ read -r _ _ _ base_owner base_repo _ <<< "$base_url"

# No checks ran, so nothing waited for the Codex PR review. Where the bot works on this PR, wait for its
# review of the gated head; the merge below stays pinned to that head (seen 2026-11-26: a no-checks repo
# merged one minute after the PR opened, while the review still ran).
if [ -n "$GATE_NOCHECKS" ]; then
  pr_number=${base_url##*/}
  # github.com only: gh api would send another host's repo and number to github.com.
  if ! [[ "$base_url" == https://github.com/*/pull/* && "$pr_number" =~ ^[0-9]+$ && -n "$base_owner" && -n "$base_repo" ]]; then
    echo "STOP: no checks ran and the PR's repo could not be read to look for a Codex review ($base_url); not merged"
    exit 1
  fi
  bot=$(gh_read api --paginate "repos/$base_owner/$base_repo/issues/$pr_number/comments?per_page=100" \
    --jq '.[] | select(.user.login == "chatgpt-codex-connector[bot]") | .id'); bot_rc=$?
  [ "$bot_rc" -ne 5 ] || net_stop "reading the PR comments to look for a Codex review"
  if [ "$bot_rc" -ne 0 ]; then
    echo "STOP: no checks ran and the PR comments could not be read to look for a Codex review; not merged"
    exit 1
  fi
  if [ -n "$bot" ]; then
    echo "gate-merge: no checks ran; waiting for the Codex PR review of $SHA" >&2
    codex_out=$(bash "$CODEX_WAIT" "$pr_number" --repo "$base_owner/$base_repo" --sha "$SHA" \
      --minutes 15); codex_rc=$?
    codex_out=${codex_out//$'\r'/}
    [ -z "$codex_out" ] || printf '%s\n' "$codex_out" >&2
    if [ "$codex_rc" -ne 0 ]; then
      echo "STOP: no completed Codex review of $SHA (codex-pr-review-wait.sh exit $codex_rc); not merged. Follow dev-deploy-safely: an independent review, then gh pr merge --squash --match-head-commit $SHA"
      exit 1
    fi
    if grep -q "^COMPLETED $SHA findings=true$" <<< "$codex_out"; then
      echo "STOP: the Codex review of $SHA has findings (above); not merged. Fix them and push, or decline each on its thread, then gh pr merge --squash --match-head-commit $SHA"
      exit 1
    fi
    if ! grep -q "^COMPLETED $SHA findings=false$" <<< "$codex_out"; then
      echo "STOP: codex-pr-review-wait.sh printed no COMPLETED line for $SHA (output above); not merged"
      exit 1
    fi
  fi
fi
RED_IF='select(.conclusion == "failure" or .conclusion == "timed_out" or .conclusion == "startup_failure")'
red="" red_suites="" base_read=""
if [ -n "$base_owner" ] && [ -n "$base_repo" ] && [ -n "$base" ] && [ "$base" != "$base_info" ]; then
  # A network error here must not skip the red-base check and merge.
  # Read one commit: the base branch's SHA now, so the three reads below agree.
  base_sha=$(gh_read api "repos/$base_owner/$base_repo/commits/$base" --jq .sha); sha_rc=$?
  [ "$sha_rc" -ne 5 ] || net_stop "reading the latest commit of the base branch $base"
  [[ "$base_sha" =~ ^[0-9a-f]{40}$ ]] || base_sha=""
  base_ref=${base_sha:-$base}
  # A Dependabot updater run (a workflow run whose path starts dynamic/dependabot/) is not CI: a
  # crashed security update must not make the base red (2026-10-28, a Pillow update blocked
  # every merge). Leave out the check runs and suites of those runs; every other failure counts.
  # If the runs cannot be read for another reason, nothing is left out.
  skip=""
  if [ -n "$base_sha" ]; then
    # --paginate prints one id per line across every page; join them after.
    skip=$(gh_read api --paginate "repos/$base_owner/$base_repo/actions/runs?head_sha=$base_sha&per_page=100" \
      --jq '.workflow_runs[] | select((.path // "") | startswith("dynamic/dependabot/")) | .check_suite_id')
    [ "$?" -ne 5 ] || net_stop "reading the Actions runs of the base branch $base"
    skip=$(printf '%s\n' "$skip" | sed '/^$/d' | paste -sd, -)
    [[ "$skip" =~ ^[0-9]+(,[0-9]+)*$ ]] || skip=""
  fi
  [ -z "$skip" ] || echo "gate-merge: ignored $(printf '%s' "$skip" | tr ',' '\n' | grep -c .) Dependabot updater run(s) on the base branch $base (not CI)" >&2
  KEEP_RUN="select((.check_suite.id // 0) as \$s | [$skip] | any(.[]; . == \$s) | not)"
  KEEP_SUITE="select(.id as \$s | [$skip] | any(.[]; . == \$s) | not)"
  red=$(gh_read api --paginate "repos/$base_owner/$base_repo/commits/$base_ref/check-runs?per_page=100" \
    --jq ".check_runs[] | $RED_IF | $KEEP_RUN | .name"); runs_rc=$?
  [ "$runs_rc" -ne 5 ] || net_stop "reading the checks of the base branch $base"
  if [ "$runs_rc" -eq 0 ]; then
    red_suites=$(gh_read api --paginate "repos/$base_owner/$base_repo/commits/$base_ref/check-suites?per_page=100" \
      --jq ".check_suites[] | $RED_IF | $KEEP_SUITE | .app.name"); suites_rc=$?
    [ "$suites_rc" -ne 5 ] || net_stop "reading the check suites of the base branch $base"
    [ "$suites_rc" -ne 0 ] || base_read=1
  fi
fi
if [ -n "$base_read" ]; then
  red=$(printf '%s\n%s\n' "$red" "$red_suites" | sed '/^$/d' | sort -u | paste -sd, - | sed 's/,/, /g')
  if [ -n "$red" ] && [ -z "$allow_red_base" ]; then
    echo "STOP: the base branch $base is red ($red); not merged. Fix $base first, or merge the fix with --allow-red-base"
    exit 1
  fi
  [ -z "$red" ] || echo "gate-merge: the base branch $base is red ($red); merging anyway, allowed by --allow-red-base" >&2
else
  echo "gate-merge: WARNING: could not read the checks of the base branch; merging without the red-base check" >&2
fi

# neutral_note: stderr only, so MERGED stays the last stdout line and the exit code is unchanged.
neutral_note() {
  [ -z "$GATE_NEUTRAL" ] || echo "NOTE: merged with a NEUTRAL optional review; read the comments above and fix real findings in a follow-up PR." >&2
  return 0
}

# pr_state: print "<state> <head sha>" (MERGED, OPEN, CLOSED). A network error is retried NET_TRIES times;
# prints nothing when it still cannot be read, and returns 5 when the last error was a network one.
pr_state() {
  gh_read pr view "$pr" ${repo_args[@]+"${repo_args[@]}"} --json state,headRefOid --jq '.state + " " + (.headRefOid // "")'
}

# read_state: sets state and head from pr_state (both empty when unreadable); returns its exit code.
read_state() {
  local out rc
  out=$(pr_state); rc=$?
  state="" head=""
  read -r state head <<< "$out"
  return "$rc"
}

# stop_other_head <merged head, may be empty>: stop when the head that merged is not the gated one.
stop_other_head() {
  [ -n "$1" ] && [ "$1" != "$SHA" ] || return 0
  echo "STOP: the PR was merged with another head ($1), not the gated $SHA; check what landed"
  exit 1
}

# merged_after_error <merged head, or empty after our own pinned call> [branch note]: the PR is merged
# although gh pr merge failed. Another head means someone else's merge: never report it as the gated one.
merged_after_error() {
  stop_other_head "$1"
  case " ${merge_flags[*]:-} " in
    *" --delete-branch "*) echo "gate-merge: ${2:-the merge landed although the call failed; check that the head branch was deleted}" >&2 ;;
  esac
  echo "MERGED $pr ($SHA)"
  neutral_note
  exit 0
}

refused() {  # refused <raw gh error>: the existing STOP for a real refusal
  # The hint goes to stderr, so STOP stays the last stdout line (callers parse it). Only a
  # ruleset refusal gets it: --admin does not fix a conflict or a moved head.
  case " ${merge_flags[*]:-} " in
    *" --admin "*) ;;
    *) case "$1" in
         *"base branch policy prohibits"*)
           echo "HINT: a ruleset rule blocked the merge; gh prints this text for every BLOCKED state. Find" \
                "the rule first: unresolved review threads (resolve them), a required review (wait for it)," \
                "a classic merge allowlist that omits an App (add the App; --admin does not help)," \
                "or a rule the author cannot satisfy alone, such as an attribution rule. Only in the last case," \
                "as a verified bypass actor with standing self-merge autonomy on your own non-deploy PR," \
                "re-run with --admin." >&2 ;;
       esac ;;
  esac
  echo "STOP: gh pr merge refused (head moved, review required, or conflict); not merged"
  exit 1
}

# transient_stop <raw gh error> <what is known about the PR>: exit 5, with the raw message.
transient_stop() {
  echo "STOP: NETWORK: transient GitHub error on the merge ($(printf '%s' "$1" | tr '\n' ' ' | head -c 300)); $2"
  exit 5
}

# rest_merge <raw gh error>: GraphQL (gh pr merge) keeps failing; the REST API often still works
# (2026-11-25). One PUT, pinned to the gated sha. Only with --admin: a REST merge by a ruleset bypass
# actor skips the rules (a required review, a merge queue) with no flag, so a caller that did not ask
# to bypass gets no REST merge. Returns when it cannot try; else it exits.
rest_merge() {
  local path number info r_state r_merged r_head out
  number=${base_url##*/}
  # github.com only: gh api would send another host's repo and number to github.com.
  [[ "$base_url" == https://github.com/* ]] || return 0
  [ -n "$base_owner" ] && [ -n "$base_repo" ] && [[ "$number" =~ ^[0-9]+$ ]] || return 0
  path="repos/$base_owner/$base_repo/pulls/$number"
  # --hostname on every call: GH_HOST must not send them to another host.
  info=$(gh_read api --hostname github.com "$path" --jq '[.state, (.merged | tostring), .head.sha] | join(" ")') || return 0
  read -r r_state r_merged r_head <<< "$info"
  [ "$r_merged" != "true" ] || merged_after_error "$r_head"
  [ "$r_state" = "open" ] && [ "$r_head" = "$SHA" ] || return 0
  case " ${merge_flags[*]:-} " in *" --admin "*) ;; *) return 0 ;; esac
  echo "gate-merge: gh pr merge keeps failing; trying the REST merge, pinned to $SHA" >&2
  if out=$("$GH" api --hostname github.com -X PUT "$path/merge" -f merge_method=squash -f "sha=$SHA" --jq .merged 2>"$NET_ERR") \
     && [ "$out" = "true" ]; then
    merged_after_error "" "the REST merge does not delete the head branch; delete it yourself"
  fi
  out=$(cat "$NET_ERR")
  [ -z "$out" ] || printf '%s\n' "$out" >&2
  info=$(gh_read api --hostname github.com "$path" --jq '[.state, (.merged | tostring), .head.sha] | join(" ")')
  read -r r_state r_merged r_head <<< "$info"
  [ "$r_merged" != "true" ] || merged_after_error "$r_head"
  # Only a state that was read may say "not merged".
  [ -n "$info" ] || transient_stop "${out:-$1}" "the PR state could not be read; check the PR"
  if [ -n "$out" ] && ! grep -qE "$NET_RE" <<< "$out"; then refused "$out"; fi
  transient_stop "${out:-$1}" "the REST merge was not confirmed. Check the PR, then run this again."
}

# A transient failure is retried MERGE_TRIES times, only while the PR still reads OPEN, with a
# growing wait; every try keeps --match-head-commit, so a moved head is refused.
try=1
# Capture gh's stderr (and still show it) so a policy refusal can get the --admin hint above.
while ! merge_err=$("$GH" pr merge "$pr" ${repo_args[@]+"${repo_args[@]}"} --squash --match-head-commit "$SHA" ${merge_flags[@]+"${merge_flags[@]}"} 2>&1 >&2); do
  [ -z "$merge_err" ] || printf '%s\n' "$merge_err" >&2
  if ! grep -qE "$NET_RE" <<< "$merge_err"; then
    # After a transient try, a "refusal" can mean the earlier try landed: only a state that was
    # read may say "not merged".
    if [ "$try" -gt 1 ]; then
      read_state
      [ "$state" != "MERGED" ] || merged_after_error "$head"
      [ -n "$state" ] || transient_stop "$merge_err" "an earlier try may have merged and the PR state could not be read; check the PR"
    fi
    refused "$merge_err"
  fi
  # A transient error can hide a merge that landed: read the state before anything else.
  read_state
  [ "$state" != "MERGED" ] || merged_after_error "$head"
  if [ "$state" = "OPEN" ] && [ "$try" -lt "$MERGE_TRIES" ]; then
    echo "gate-merge: transient GitHub error on the merge, try $try of $MERGE_TRIES; again in $((NET_SLEEP * try))s" >&2
    sleep "$((NET_SLEEP * try))"
    try=$((try + 1))
    continue
  fi
  [ "$state" = "CLOSED" ] || rest_merge "$merge_err"
  if [ -z "$state" ]; then
    transient_stop "$merge_err" "the PR state could not be read; check the PR before running this again"
  fi
  transient_stop "$merge_err" "the PR is '$state', not merged. Run this again."
done
read_state; state_rc=$?
if [ "$state" != "MERGED" ] && [ "$state_rc" -eq 5 ]; then
  echo "STOP: NETWORK: the merge call returned, but the PR state could not be read; check the PR, do not merge again blind"
  exit 5
fi
[ "$state" = "MERGED" ] || { echo "STOP: the PR state is '${state:-unknown}', not MERGED"; exit 1; }
# gh pr merge also succeeds on a PR someone else already merged (with a later head).
stop_other_head "$head"
# The exit code stays the status of the MERGED echo (1 when stdout is closed), as before the NOTE existed.
if echo "MERGED $pr ($SHA)"; then merged_rc=0; else merged_rc=1; fi
neutral_note
exit "$merged_rc"
