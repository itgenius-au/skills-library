#!/usr/bin/env bash
# Tests for codex-pr-review-wait.sh with a fake gh that prints fixed API results.

set -u

TEST_DIR=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
SUBJECT="$TEST_DIR/../codex-pr-review-wait.sh"

shellcheck "$SUBJECT" "$0" || exit 1

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
failures=0

# Fake gh. Issue comments come from the fixtures named in FAKE_ISSUE (one per call; the last
# one repeats), inline review comments from FAKE_INLINE, and `gh pr view` prints FAKE_HEAD.
# A FAIL entry in FAKE_ISSUE or FAKE_INLINE_SEQ (one fixture per call) fails that one read. FAKE_FAIL=issue or FAKE_FAIL=inline makes that call fail; FAKE_FAIL=state, head or date prints the value, then exits 1. Every call is logged to FAKE_LOG.
# A commits/<prefix> lookup (short --sha) prints FAKE_EXPAND, or fails like GitHub's 422 when it is empty.
cat > "$WORK/gh" <<'SH'
#!/usr/bin/env bash
printf '%s\n' "$*" >> "$FAKE_LOG"
pick() {
  local list count i
  read -r -a list <<< "${1}"
  count=$(grep -c "${2}" "$FAKE_LOG")
  i=$((count - 1))
  [ "$i" -lt "${#list[@]}" ] || i=$((${#list[@]} - 1))
  [ "${list[$i]}" != FAIL ] || { echo "HTTP 502: Bad Gateway" >&2; exit 1; }
  cat "$FAKE_DIR/${list[$i]}.json"
}
if [ "${1}" = pr ] && [ "${2:-}" = comment ]; then
  [ "${FAKE_FAIL:-}" = post ] && { echo "HTTP 403" >&2; exit 1; }
  exit 0
fi
if [ "${1}" = pr ] && case "$*" in *"--json state"*) true ;; *) false ;; esac; then
  printf '%s\n' "${FAKE_STATE-OPEN}"
  [ "${FAKE_FAIL:-}" = state ] && exit 1
  exit 0
fi
if [ "${1}" = pr ]; then
  printf '%s\n' "${FAKE_HEAD:-}"
  [ "${FAKE_FAIL:-}" = head ] && exit 1
  exit 0
fi
case "$*" in
  *repos/*/commits/*)
    case "$*" in *"--jq .commit.committer.date"*)
      printf '%s\n' "${FAKE_COMMIT_DATE-2026-11-19T10:00:00Z}"
      [ "${FAKE_FAIL:-}" = date ] && exit 1
      exit 0 ;; esac
    case "$*" in *"--jq .sha"*) ;; *) echo "fake gh: commits lookup without --jq .sha" >&2; exit 1 ;; esac
    [ -n "${FAKE_EXPAND:-}" ] || { echo "HTTP 422: No commit found for SHA" >&2; exit 1; }
    printf '%s\n' "$FAKE_EXPAND" ;;
  *issues/*/comments*)
    [ "${FAKE_FAIL:-}" = issue ] && { echo "HTTP 502: Bad Gateway" >&2; exit 1; }
    pick "$FAKE_ISSUE" "issues/" ;;
  *pulls/*/comments*)
    [ "${FAKE_FAIL:-}" = inline ] && { echo "HTTP 502: Bad Gateway" >&2; exit 1; }
    pick "${FAKE_INLINE_SEQ:-${FAKE_INLINE:-no_inline}}" "pulls/" ;;
esac
SH
chmod +x "$WORK/gh"

SHA=aaaa1111bbbb2222cccc3333dddd4444eeee5555
OTHER=ffff0000ffff0000ffff0000ffff0000ffff0000
TWIN=aaaa1111bbbb2222cccc3333dddd4444eeee9999  # same first 36 characters as SHA

fixture() { printf '%s\n' "${2}" > "$WORK/${1}.json"; }
# summary SHA STATUS FINDINGS: a Codex summary comment, as the API returns its body.
summary() {
  python3 -c 'import json, sys
sha, status, findings = sys.argv[1:4]
state = {"code_review": {"commit_sha": sha, "has_any_findings": findings == "true",
         "has_unresolved_findings": findings == "true", "status": status},
         "security_review": {"commit_sha": None, "status": None}}
body = "<!-- codex-pull-request-review-summary -->\n<!-- codex-review-state:v1 " + json.dumps(state) + " -->\n\n## Codex Review Summary"
print(json.dumps({"user": {"login": "chatgpt-codex-connector[bot]"}, "body": body}))' "$1" "$2" "$3"
}
other_comment='{"user":{"login":"someone"},"body":"@codex review"}'

fixture no_comments '[]'
fixture running "[$other_comment,$(summary "$SHA" running false)]"
fixture done_findings "[$other_comment,$(summary "$SHA" completed true)]"
fixture done_clean "[$(summary "$SHA" completed false)]"
fixture done_twin "[$(summary "$TWIN" completed true)]"
fixture done_other "[$(summary "$OTHER" completed true)]"
# Two pages, as `gh api --paginate` prints them: two arrays back to back.
# A person pasting a completed marker is not the bot's review.
fixture spoof "[$(summary "$SHA" completed false | sed 's/chatgpt-codex-connector\[bot\]/someone/')]"
fixture two_pages "[$other_comment][$(summary "$OTHER" completed false),$(summary "$SHA" completed true)]"
fixture no_inline '[]'
BOT='"user":{"login":"chatgpt-codex-connector[bot]"}'
fixture inline "[{$BOT,\"commit_id\":\"$SHA\",\"in_reply_to_id\":null,\"path\":\"scripts/a.py\",\"line\":12,\"body\":\"**P2** Keep the amount out\"},
 {$BOT,\"commit_id\":\"$SHA\",\"in_reply_to_id\":7,\"path\":\"scripts/a.py\",\"line\":12,\"body\":\"reply from us\"},
 {\"user\":{\"login\":\"someone\"},\"commit_id\":\"$SHA\",\"in_reply_to_id\":null,\"path\":\"scripts/a.py\",\"line\":3,\"body\":\"a person's note\"},
 {$BOT,\"commit_id\":\"$OTHER\",\"in_reply_to_id\":null,\"path\":\"scripts/b.py\",\"line\":3,\"body\":\"old head finding\"}]"
fixture bad_inline 'not json'


# run NAME EXPECT_RC ISSUE_FIXTURES [ARGS...]: runs the subject; output in $WORK/NAME.out.
run() {
  local name="$1" want="$2" issue="$3"
  shift 3
  : > "$WORK/$name.log"
  FAKE_DIR="$WORK" FAKE_LOG="$WORK/$name.log" FAKE_ISSUE="$issue" PATH="$WORK:$PATH" \
    CODEX_WAIT_INTERVAL="${INTERVAL:-0}" "$SUBJECT" "$@" > "$WORK/$name.out" 2>&1 &
  local pid=$! waited=0
  while kill -0 "$pid" 2>/dev/null && [ "$waited" -lt 100 ]; do sleep 0.1; waited=$((waited + 1)); done
  if kill -0 "$pid" 2>/dev/null; then
    kill "$pid" 2>/dev/null; wait "$pid" 2>/dev/null
    echo "FAIL $name: still running after 10 s (hang)"; failures=$((failures + 1)); return 1
  fi
  wait "$pid"
  local rc=$?
  if [ "$rc" -ne "$want" ]; then
    echo "FAIL $name: exit $rc, want $want"; sed 's/^/  /' "$WORK/$name.out"; failures=$((failures + 1)); return 1
  fi
  return 0
}
has() { grep -qF -- "$2" "$WORK/$1.out" || { echo "FAIL $1: output lacks: $2"; sed 's/^/  /' "$WORK/$1.out"; failures=$((failures + 1)); }; }
lacks() { if grep -qF -- "$2" "$WORK/$1.out"; then echo "FAIL $1: output has: $2"; failures=$((failures + 1)); fi; }

# 1. Completed with findings: prints COMPLETED and only this head's top-level inline findings.
FAKE_INLINE=inline run findings 0 done_findings 12 --repo example/repo --sha "$SHA" --minutes 1 \
  && { has findings "COMPLETED $SHA findings=true"; has findings "scripts/a.py:12 **P2** Keep the amount out";
       lacks findings "reply from us"; lacks findings "old head finding";
       lacks findings "a person's note"; }

# 2. Completed and clean.
run clean 0 done_clean 12 --repo example/repo --sha "$SHA" --minutes 1 \
  && has clean "COMPLETED $SHA findings=false"

# 3. A review of another head does not count: one check, then TIMEOUT.
run other 1 done_other 12 --repo example/repo --sha "$SHA" --minutes 0 \
  && { has other "TIMEOUT"; lacks other "COMPLETED"; }

# 3b. A review of a commit that only shares a prefix does not count.
run twin 1 done_twin 12 --repo example/repo --sha "$SHA" --minutes 0 \
  && { has twin "TIMEOUT"; lacks twin "COMPLETED"; }

# 4. Still running at the limit: TIMEOUT, exit 1.
run running 1 running 12 --repo example/repo --sha "$SHA" --minutes 0 \
  && has running "TIMEOUT"

# 5. Running first, then completed on the next poll: exit 0 after two issue-comment reads.
run later 0 "running done_clean" 12 --repo example/repo --sha "$SHA" --minutes 1 \
  && { has later "COMPLETED $SHA"; [ "$(grep -c 'issues/' "$WORK/later.log")" = 2 ] \
       || { echo "FAIL later: want 2 polls, got $(grep -c 'issues/' "$WORK/later.log")"; failures=$((failures + 1)); }; }

# 5b. A completed marker in a comment from a person does not count.
run spoof 1 spoof 12 --repo example/repo --sha "$SHA" --minutes 0 \
  && { has spoof "TIMEOUT"; lacks spoof "COMPLETED"; }

# 6. Two pages of comments (gh --paginate prints arrays back to back): the marker on page 2 counts.
run pages 0 two_pages 12 --repo example/repo --sha "$SHA" --minutes 1 \
  && has pages "COMPLETED $SHA findings=true"

# 7. A short SHA is expanded to the full SHA, and the review is matched on the full SHA (positive control).
FAKE_EXPAND="$SHA" run short 0 done_clean 12 --repo example/repo --sha "${SHA:0:7}" --minutes 1 \
  && { has short "COMPLETED $SHA findings=false"; grep -q "^api repos/example/repo/commits/${SHA:0:7} " "$WORK/short.log" \
       || { echo "FAIL short: no commits lookup of the prefix"; failures=$((failures + 1)); }; }
# 7b. Upper-case prefix: expanded with a lower-case lookup.
FAKE_EXPAND="$SHA" run shortup 0 done_clean 12 --repo example/repo --sha "$(printf '%s' "${SHA:0:12}" | tr a-f A-F)" --minutes 1 \
  && { has shortup "COMPLETED $SHA findings=false"; grep -q "^api repos/example/repo/commits/${SHA:0:12} " "$WORK/shortup.log" \
       || { echo "FAIL shortup: lookup not lower-cased"; failures=$((failures + 1)); }; }
# 7c. An ambiguous or unknown prefix (the lookup fails): exit 4 with the specific message, no polling.
SHORTMSG="is not a full 40-character SHA and could not be expanded on example/repo"
run unknownpfx 4 done_clean 12 --repo example/repo --sha "${SHA:0:7}" --minutes 1 \
  && { has unknownpfx "$SHORTMSG"; has unknownpfx "rev-parse HEAD"; lacks unknownpfx "usage:"
       ! grep -q 'issues/' "$WORK/unknownpfx.log" || { echo "FAIL unknownpfx: polled anyway"; failures=$((failures + 1)); }; }
# 7d. A lookup that answers with a commit outside the prefix, or a non-40-hex value, is refused.
FAKE_EXPAND="$OTHER" run wrongpfx 4 done_clean 12 --repo example/repo --sha "${SHA:0:7}" --minutes 1 \
  && has wrongpfx "$SHORTMSG"
FAKE_EXPAND="${SHA:0:20}" run shortans 4 done_clean 12 --repo example/repo --sha "${SHA:0:7}" --minutes 1 \
  && has shortans "$SHORTMSG"
# 7e. Malformed values: not hex, under 7 characters, or over 40. Specific message, and no lookup is made.
run nothex 4 done_clean 12 --repo example/repo --sha "zzzzzzzzzz" --minutes 1 \
  && { has nothex "$SHORTMSG"; ! grep -q 'commits/' "$WORK/nothex.log" || { echo "FAIL nothex: looked up"; failures=$((failures + 1)); }; }
FAKE_EXPAND="$SHA" run tooshort 4 done_clean 12 --repo example/repo --sha "${SHA:0:6}" --minutes 1 \
  && { has tooshort "$SHORTMSG"; ! grep -q 'commits/' "$WORK/tooshort.log" || { echo "FAIL tooshort: looked up"; failures=$((failures + 1)); }; }
FAKE_EXPAND="$SHA" run longhex 4 done_clean 12 --repo example/repo --sha "${SHA}0" --minutes 1 \
  && { has longhex "$SHORTMSG"; ! grep -q 'commits/' "$WORK/longhex.log" || { echo "FAIL longhex: looked up"; failures=$((failures + 1)); }; }
# 7e2. An explicitly empty --sha is malformed too: it must not fall back to the PR head.
FAKE_HEAD="$SHA" run emptysha 4 done_clean 12 --repo example/repo --sha "" --minutes 1 \
  && { has emptysha "$SHORTMSG"; ! grep -q 'pr view' "$WORK/emptysha.log" || { echo "FAIL emptysha: read the PR head"; failures=$((failures + 1)); }; }
# 7f. A full SHA is used as given: no commits lookup.
run fullsha 0 done_clean 12 --repo example/repo --sha "$SHA" --minutes 1 \
  && { has fullsha "COMPLETED $SHA findings=false"; ! grep -q 'commits/' "$WORK/fullsha.log" || { echo "FAIL fullsha: looked up"; failures=$((failures + 1)); }; }

# 8. No --sha: the PR head from `gh pr view` is used.
FAKE_HEAD="$SHA" run head 0 done_clean 12 --repo example/repo --minutes 1 \
  && { has head "COMPLETED $SHA"; grep -q '^pr view 12' "$WORK/head.log" \
       || { echo "FAIL head: no gh pr view call"; failures=$((failures + 1)); }; }

# 9. A failing API call is retried until the limit, then TIMEOUT (never a false COMPLETED).
FAKE_FAIL=issue run apifail 1 done_clean 12 --repo example/repo --sha "$SHA" --minutes 0 \
  && { has apifail "TIMEOUT"; lacks apifail "COMPLETED"; }

# 10. Usage errors exit 4.
run nopr 4 done_clean --repo example/repo --sha "$SHA" && has nopr "usage"
run norepo 4 done_clean 12 --sha "$SHA" && has norepo "usage"
run badmin 4 done_clean 12 --repo example/repo --sha "$SHA" --minutes x && has badmin "usage"
run nohead 4 done_clean 12 --repo example/repo --minutes 1 && has nohead "head"
run octal 4 done_clean 12 --repo example/repo --sha "$SHA" --minutes 08 && has octal "usage"
run huge 4 done_clean 12 --repo example/repo --sha "$SHA" --minutes 99999 && has huge "usage"
run over 4 done_clean 12 --repo example/repo --sha "$SHA" --minutes 1441 && has over "usage"
run unknown 4 done_clean 12 --repo example/repo --sha "$SHA" --bogus && has unknown "usage"
run twopr 4 done_clean 12 13 --repo example/repo --sha "$SHA" && has twopr "usage"
for opt in --repo --sha --minutes; do
  run "trail${opt#--}" 4 done_clean 12 --repo example/repo --sha "$SHA" "$opt" && has "trail${opt#--}" "usage"
done

# 11. The inline-findings read fails: not COMPLETED; retried until the limit, then TIMEOUT.
FAKE_FAIL=inline run inlinefail 1 done_findings 12 --repo example/repo --sha "$SHA" --minutes 0 \
  && { has inlinefail "TIMEOUT"; lacks inlinefail "COMPLETED"; }
FAKE_INLINE=bad_inline run inlinebad 1 done_findings 12 --repo example/repo --sha "$SHA" --minutes 0 \
  && { has inlinebad "TIMEOUT"; lacks inlinebad "COMPLETED"; }

# 12. A long poll interval never sleeps past the limit (--minutes 0 with a 1-hour interval ends at once).
INTERVAL=3600 run nosleep 1 running 12 --repo example/repo --sha "$SHA" --minutes 0 && has nosleep "TIMEOUT"


# 12. Request-on-need: the bot has commented on this PR (another head), and this head has no review and
# no request after its push: post ONE @codex review, then poll.
posted() { grep -c '^pr comment 12 --repo example/repo --body @codex review' "$WORK/$1.log"; }
want_posts() { [ "$(posted "$1")" = "$2" ] || { echo "FAIL $1: want $2 post(s), got $(posted "$1")"; failures=$((failures + 1)); }; }
bot_other="$(summary "$OTHER" completed false)"
fixture old_request "[$bot_other,{\"user\":{\"login\":\"someone\"},\"body\":\"@codex review\",\"created_at\":\"2026-11-19T09:00:00Z\"}]"
fixture new_request "[$bot_other,{\"user\":{\"login\":\"someone\"},\"body\":\"@codex review\",\"created_at\":\"2026-11-19T11:00:00Z\"}]"
fixture bad_marker '[{"user":{"login":"chatgpt-codex-connector[bot]"},"body":"<!-- codex-review-state:v1 {not json} -->"}]'
export FAKE_HEAD="$SHA"
run req 1 done_other 12 --repo example/repo --sha "$SHA" --minutes 0 \
  && { has req "posted @codex review"; has req "TIMEOUT"; want_posts req 1; }
# 12b. Polling for several rounds still posts only once.
run reqonce 0 "done_other done_other done_clean" 12 --repo example/repo --sha "$SHA" --minutes 1 \
  && { has reqonce "COMPLETED $SHA"; want_posts reqonce 1; }
# 12c. A request from before the push does not count: post. One made after it does: no post.
run reqold 1 old_request 12 --repo example/repo --sha "$SHA" --minutes 0 && want_posts reqold 1
run reqnew 1 new_request 12 --repo example/repo --sha "$SHA" --minutes 0 && want_posts reqnew 0
# 12d. A review of this head (running) means no request.
run reqrunning 1 running 12 --repo example/repo --sha "$SHA" --minutes 0 && want_posts reqrunning 0
# 12e. --no-request keeps the old behaviour.
run noreq 1 done_other 12 --repo example/repo --sha "$SHA" --minutes 0 --no-request \
  && { has noreq "TIMEOUT"; want_posts noreq 0; }
# 12f. A failed post is reported and the wait goes on; an unreadable commit date skips the request.
FAKE_FAIL=post run postfail 1 done_other 12 --repo example/repo --sha "$SHA" --minutes 0 \
  && { has postfail "posting @codex review failed"; has postfail "TIMEOUT"; }
FAKE_COMMIT_DATE="" run nodate 1 done_other 12 --repo example/repo --sha "$SHA" --minutes 0 \
  && { has nodate "cannot read the commit date"; want_posts nodate 0; }
# 12g. A PR the bot has not commented on yet: no post on the first look (the bot reviews a first head
# itself), a post on the next look when still nothing; no second look with --minutes 0.
run fresh0 1 no_comments 12 --repo example/repo --sha "$SHA" --minutes 0 && want_posts fresh0 0
run fresh 0 "no_comments no_comments done_clean" 12 --repo example/repo --sha "$SHA" --minutes 1 \
  && { has fresh "COMPLETED $SHA"; want_posts fresh 1; }
run freshbot 0 "no_comments done_clean" 12 --repo example/repo --sha "$SHA" --minutes 1 \
  && want_posts freshbot 0
# 12h. --sha that is not the PR head: no post. With no --sha the PR head is used.
FAKE_HEAD="$OTHER" run notheadsha 1 done_other 12 --repo example/repo --sha "$SHA" --minutes 0 \
  && { has notheadsha "is not the PR head"; want_posts notheadsha 0; }
run nosha 1 done_other 12 --repo example/repo --minutes 0 && want_posts nosha 1
# 12i. A malformed Codex marker: no post, and the user is told.
run badmarker 1 bad_marker 12 --repo example/repo --sha "$SHA" --minutes 0 \
  && { has badmarker "cannot read the Codex comments"; want_posts badmarker 0; }
# 12j. A merged PR: no post. An upper-case full --sha is matched as the PR head.
# The head has no review and no request near its push, so none will come: NO_REVIEW, exit 1, after two
# looks in a row. --minutes 1 with no early exit would loop for 60 s and fail the 10 s hang check.
FAKE_STATE=MERGED run merged 1 done_other 12 --repo example/repo --sha "$SHA" --minutes 1 --stop-if-unrequested \
  && { has merged "NO_REVIEW: example/repo#12 is MERGED"; lacks merged "TIMEOUT"; want_posts merged 0;
       [ "$(grep -c 'issues/' "$WORK/merged.log")" = 2 ] \
         || { echo "FAIL merged: want 2 polls, got $(grep -c 'issues/' "$WORK/merged.log")"; failures=$((failures + 1)); }; }
# A request an hour before the commit date is outside the 10-minute window: NO_REVIEW (positive control
# for the date test).
FAKE_STATE=MERGED run mergedold 1 old_request 12 --repo example/repo --sha "$SHA" --minutes 1 --stop-if-unrequested \
  && { has mergedold "NO_REVIEW"; want_posts mergedold 0; }
# 12k. A merged PR keeps waiting when a review can still come, or a read is in doubt. Each case runs
# three polls (two would be enough for NO_REVIEW) and must reach the review on poll 3: exit 0, no NO_REVIEW.
fixture skew_request "[$bot_other,{\"user\":{\"login\":\"someone\"},\"body\":\"@codex review\",\"created_at\":\"2026-11-19T09:55:00Z\"}]"
fixture edge_request "[$bot_other,{\"user\":{\"login\":\"someone\"},\"body\":\"@codex review\",\"created_at\":\"2026-11-19T09:50:00Z\"}]"
waits() {  # waits NAME FIXTURE [ARGS...]: two looks at FIXTURE, then a completed review
  local name="$1" fx="$2"; shift 2
  FAKE_STATE="${FAKE_STATE-MERGED}" run "$name" 0 "$fx $fx done_clean" 12 --repo example/repo --sha "$SHA" --minutes 1 --stop-if-unrequested "$@" \
    && { has "$name" "COMPLETED $SHA"; lacks "$name" "NO_REVIEW"; want_posts "$name" 0
         [ "$(grep -c 'issues/' "$WORK/$name.log")" = 3 ] \
           || { echo "FAIL $name: want 3 polls, got $(grep -c 'issues/' "$WORK/$name.log")"; failures=$((failures + 1)); }; }
}
waits mergedreq new_request
# Without --stop-if-unrequested a merged PR never stops early: it reaches the review on poll 3.
FAKE_STATE=MERGED run mergeddefault 0 "done_other done_other done_clean" 12 --repo example/repo --sha "$SHA" --minutes 1 \
  && { has mergeddefault "COMPLETED $SHA"; lacks mergeddefault "NO_REVIEW"; }
waits mergedskew skew_request
waits mergededge edge_request          # exactly 10 minutes before the commit date counts as a request
waits mergedrun running
waits mergedfresh no_comments
waits mergedbad bad_marker
waits mergednoreq done_other --no-request
FAKE_HEAD="$OTHER" waits mergedhist done_other
FAKE_STATE=CLOSED waits closed done_other
for f in state head date; do FAKE_FAIL="$f" waits "mergedfail$f" done_other; done
FAKE_COMMIT_DATE="" waits mergednodate done_other
FAKE_STATE="" waits nostate done_other
# A failed comment read between two positive looks resets the count: no NO_REVIEW on the look after it.
fixture fail_page 'not json'
FAKE_STATE=MERGED run mergedgap 0 "done_other fail_page done_other done_clean" 12 --repo example/repo --sha "$SHA" --minutes 1 --stop-if-unrequested \
  && { has mergedgap "COMPLETED $SHA"; lacks mergedgap "NO_REVIEW"; }
FAKE_STATE=MERGED run mergedgapfail 0 "done_other FAIL done_other done_clean" 12 --repo example/repo --sha "$SHA" --minutes 1 --stop-if-unrequested \
  && { has mergedgapfail "COMPLETED $SHA"; lacks mergedgapfail "NO_REVIEW"; has mergedgapfail "reading the PR comments failed"; }
# A completed review of the head seen once (its findings read failed) blocks a later NO_REVIEW, even when
# the summary then moves to another head.
# Poll 1 is a positive look, poll 2 sees the completed review but its findings read fails, polls 3 and 4
# see another head's summary: no NO_REVIEW, and poll 5 reports the review.
FAKE_STATE=MERGED FAKE_INLINE_SEQ="FAIL no_inline" run mergedseen 0 "done_other done_clean done_other done_other done_clean" 12 --repo example/repo --sha "$SHA" --minutes 1 --stop-if-unrequested \
  && { has mergedseen "COMPLETED $SHA"; lacks mergedseen "NO_REVIEW"; }
# One look only (--minutes 0): never NO_REVIEW. The merged note prints once, not per poll.
FAKE_STATE=MERGED run mergedonce 1 done_other 12 --repo example/repo --sha "$SHA" --minutes 0 --stop-if-unrequested \
  && { has mergedonce "TIMEOUT"; lacks mergedonce "NO_REVIEW"; }
[ "$(grep -c 'the PR is merged' "$WORK/mergedreq.out")" = 1 ] \
  || { echo "FAIL mergedreq: want the merged note once, got $(grep -c 'the PR is merged' "$WORK/mergedreq.out")"; failures=$((failures + 1)); }
# 12l. A review that completed before the merge is still reported (no NO_REVIEW check runs).
FAKE_STATE=MERGED run mergeddone 0 done_clean 12 --repo example/repo --sha "$SHA" --minutes 1 \
  && { has mergeddone "COMPLETED $SHA findings=false"; lacks mergeddone "NO_REVIEW"; }
run upsha 1 done_other 12 --repo example/repo --sha "$(printf '%s' "$SHA" | tr a-f A-F)" --minutes 0 && want_posts upsha 1
unset FAKE_HEAD

if [ "$failures" -eq 0 ]; then echo "PASS: codex-pr-review-wait.sh"; exit 0; fi
echo "FAILED: $failures"
exit 1
