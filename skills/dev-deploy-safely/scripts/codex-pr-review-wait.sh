#!/usr/bin/env bash
# codex-pr-review-wait.sh: wait for the Codex PR review of one head commit, then print its findings.
#
# Usage: codex-pr-review-wait.sh <pr-number> --repo owner/name [--sha <head sha>] [--minutes N] [--no-request] [--stop-if-unrequested]
#   <pr-number>  the pull request number
#   --repo       the repository (owner/name)
#   --sha        the head commit to wait for; default: the PR's current head. Pass the full 40
#                characters. A 7 to 39 character hex prefix is expanded to the full SHA with
#                `gh api repos/<repo>/commits/<prefix>` (GitHub refuses an ambiguous or unknown
#                prefix); the review is still matched on the full SHA only. A value that is not
#                hex, is under 7 or over 40 characters, or cannot be expanded exits 4 with a message.
#   --minutes    how long to wait, 0 to 1440 (default 15); 0 checks once
#   --no-request keep the old behaviour: never post a review request, only wait
#   --stop-if-unrequested  on a merged PR, stop early with NO_REVIEW (below). Use it only where the
#                bot reviews a head only when asked. Without it a merged PR waits out the limit as before.
#
# The bot may not review a new head on its own. So on the first
# successful read, when that head has no Codex review and no `@codex review` comment made after the
# commit's date (the API gives no push time, so the commit date stands in for it), the script posts
# ONE `@codex review` comment on the PR (once per run), then polls. It posts only when the SHA is the
# PR head, re-read just before the post. On a PR with no Codex comment at all it waits one poll first (the bot reviews a first head
# by itself), so a run with --minutes 0 posts nothing there. A failed read of the commit date, the PR
# head or the comments, or a failed post, skips the request and says so. It never posts on a PR that
# is not open. With --stop-if-unrequested, on a MERGED PR, when two looks in a row find that the PR head is this SHA, the bot has
# commented on the PR before, and the head has no review marker and no `@codex review` issue comment
# later than 10 minutes before its commit date, no review will come: it prints `NO_REVIEW: ...` and
# exits 1 early, instead of waiting out the limit (seen 2026-11-25: a 15-minute wait on a PR merged before
# its head was requested). A closed PR (it can reopen), an older --sha, a failed read, --no-request and
# --minutes 0 keep the old wait. A request typed in a review body is not read, and a repo whose bot
# reviews every push on its own can see a false NO_REVIEW, so it is a heuristic: callers treat it
# like TIMEOUT (exit 1, "no completed review") and keep their later re-check of the comments. In a repo with no Codex bot, pass --no-request: the request would
# only add a comment.
#
# The Codex PR review (the chatgpt-codex-connector bot) is not a check, so pr-checks-green.sh and
# gate-merge.sh do not wait for it. Its summary comment carries a `codex-review-state:v1 {...}`
# marker with the reviewed commit and a status. This script reads the PR's issue comments every
# CODEX_WAIT_INTERVAL seconds (default 60) until a marker shows `"status":"completed"` for that
# commit, then prints `COMPLETED <sha> findings=<true|false>` and the review's top-level inline
# Codex findings on that commit (`path:line body`, one per line). A failed or unparsable API read
# counts as "not yet". Each sleep is capped to the time left; one gh call can still run past the
# limit, since gh has no timeout flag.
# The bot edits ONE summary comment in place, so only the latest reviewed commit is visible: an
# older head reads as TIMEOUT. After a push, the old head's marker stays until the new review ends.
#
# Exit: 0 completed; 1 TIMEOUT or NO_REVIEW (no completed review for that commit); 4 usage error.
set -uo pipefail
# A Python 3 that really runs, never the Windows Store stub (scripts/_find-python.sh). Without that
# file (a copied script), python3 as before. PYTHON_BIN is empty when none runs.
# shellcheck source=/dev/null
if [ -f "$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)/_find-python.sh" ]; then . "$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)/_find-python.sh"; find_python || PYTHON_BIN=""; else PYTHON_BIN=$(command -v python3 2>/dev/null || true); fi

usage() { echo "usage: codex-pr-review-wait.sh <pr-number> --repo owner/name [--sha <sha>] [--minutes N] [--no-request] [--stop-if-unrequested]" >&2; exit 4; }

PR="" REPO="" SHA="" SHA_GIVEN="" MINUTES=15 NO_REQUEST="" REQUEST_DONE="" LAST_LOOK="" NO_REVIEW_LOOKS=0 MERGED_SAID="" STOP_UNREQUESTED="" REVIEW_SEEN=""
while [ $# -gt 0 ]; do
  case "$1" in
    --no-request) NO_REQUEST=1; shift ;;
    --stop-if-unrequested) STOP_UNREQUESTED=1; shift ;;
    --repo|--sha|--minutes)
      [ $# -ge 2 ] || usage
      case "$1" in --repo) REPO="$2" ;; --sha) SHA="$2"; SHA_GIVEN=1 ;; --minutes) MINUTES="$2" ;; esac
      shift 2 ;;
    -*) usage ;;
    *) [ -z "$PR" ] || usage; PR="$1"; shift ;;
  esac
done
# Decimal only: a leading zero (08) would be read as octal by bash arithmetic.
if ! { [[ "$PR" =~ ^[1-9][0-9]*$ ]] && [ -n "$REPO" ] && [[ "$MINUTES" =~ ^(0|[1-9][0-9]{0,3})$ ]] && [ "$MINUTES" -le 1440 ]; }; then
  usage
fi
# The review is matched on the full SHA only: an abbreviation can match another commit's review
# marker. A 7 to 39 character hex prefix is expanded once through GitHub first.
bad_sha() {
  echo "codex-pr-review-wait: --sha $SHA is not a full 40-character SHA and could not be expanded on $REPO; pass the full SHA (git rev-parse HEAD) or omit --sha to use the PR head" >&2
  exit 4
}
if [ -n "$SHA_GIVEN" ] && ! [[ "$SHA" =~ ^[0-9a-fA-F]{40}$ ]]; then
  [[ "$SHA" =~ ^[0-9a-fA-F]{7,39}$ ]] || bad_sha
  prefix=$(printf '%s' "$SHA" | tr 'A-F' 'a-f')
  full=$(gh api "repos/$REPO/commits/$prefix" --jq .sha 2>/dev/null) || bad_sha
  full=$(printf '%s' "$full" | tr 'A-F' 'a-f')
  [[ "$full" =~ ^[0-9a-f]{40}$ ]] || bad_sha
  [ "${full#"$prefix"}" != "$full" ] || bad_sha
  SHA="$full"
fi
SHA=$(printf '%s' "$SHA" | tr 'A-F' 'a-f')
INTERVAL="${CODEX_WAIT_INTERVAL:-60}"
[[ "$INTERVAL" =~ ^(0|[1-9][0-9]{0,3})$ ]] || INTERVAL=60
deadline=$(( $(date +%s) + MINUTES * 60 ))

if [ -z "$SHA" ]; then
  SHA=$(gh pr view "$PR" --repo "$REPO" --json headRefOid --jq .headRefOid 2>/dev/null)
  [ -n "$SHA" ] || { echo "codex-pr-review-wait: cannot read the PR head; pass --sha" >&2; exit 4; }
fi

# Reads gh api --paginate output (arrays back to back) on stdin. Prints "<full sha> <true|false>"
# for the last completed Codex review of commit $1, or nothing.
completed_state() {
  "$PYTHON_BIN" -c '
import json, re, sys
want = sys.argv[1].lower()
text = sys.stdin.read()
dec, pos, found = json.JSONDecoder(), 0, None
while True:
    while pos < len(text) and text[pos].isspace():
        pos += 1
    if pos >= len(text):
        break
    page, pos = dec.raw_decode(text, pos)
    for c in page if isinstance(page, list) else []:
        if (c.get("user") or {}).get("login") != "chatgpt-codex-connector[bot]":
            continue
        m = re.search(r"codex-review-state:v1 (\{.*?\}) -->", c.get("body") or "", re.S)
        if not m:
            continue
        review = json.loads(m.group(1)).get("code_review") or {}
        sha = (review.get("commit_sha") or "").lower()
        if sha and sha == want and review.get("status") == "completed":
            found = (sha, "true" if review.get("has_any_findings") else "false")
if found:
    print(*found)
' "$1"
}

# Reads gh api --paginate issue comments on stdin; $1 = full head SHA, $2 = that commit's date.
# Prints "yes" when the head has no Codex review marker (any status) and no comment that asks for
# `@codex review` made after the commit date; "wait" when it would be "yes" but the bot has not
# commented on this PR at all; "no" otherwise. Prints nothing on a parse error.
request_needed() {
  "$PYTHON_BIN" -c '
import json, re, sys
from datetime import datetime, timedelta
want, since = sys.argv[1].lower(), sys.argv[2]
skew = int(sys.argv[3]) if len(sys.argv) > 3 else 0
if skew:
    since = (datetime.strptime(since, "%Y-%m-%dT%H:%M:%SZ") - timedelta(seconds=skew)).strftime("%Y-%m-%dT%H:%M:%SZ")
bot_seen = False
text = sys.stdin.read()
dec, pos, need = json.JSONDecoder(), 0, True
while True:
    while pos < len(text) and text[pos].isspace():
        pos += 1
    if pos >= len(text):
        break
    page, pos = dec.raw_decode(text, pos)
    for c in page if isinstance(page, list) else []:
        body = c.get("body") or ""
        if (c.get("user") or {}).get("login") == "chatgpt-codex-connector[bot]":
            bot_seen = True
            m = re.search(r"codex-review-state:v1 (\{.*?\}) -->", body, re.S)
            if m and ((json.loads(m.group(1)).get("code_review") or {}).get("commit_sha") or "").lower() == want:
                need = False
        elif re.search(r"@codex\s+review\b", body, re.I) and ((c.get("created_at") or "") >= since if skew else (c.get("created_at") or "") > since):
            need = False
print(("yes" if bot_seen else "wait") if need else "no")
' "$1" "$2" "${3:-0}"
}

# True only when every read succeeds, $SHA is the PR head, and the head has no Codex review marker
# and no `@codex review` request made later than 10 minutes before its commit date (the window
# allows for a committer clock that runs ahead of GitHub's). Any failure returns false.
merged_never_reviewed() {
  local head since ask
  [ -z "$REVIEW_SEEN" ] || return 1
  head=$(gh pr view "$PR" --repo "$REPO" --json headRefOid --jq .headRefOid 2>/dev/null) || return 1
  [ "$(printf '%s' "$head" | tr 'A-F' 'a-f')" = "$SHA" ] || return 1
  since=$(gh api "repos/$REPO/commits/$SHA" --jq .commit.committer.date 2>/dev/null) || return 1
  [[ "$since" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}Z$ ]] || return 1
  ask=$(printf '%s' "$pages" | request_needed "$SHA" "$since" 600 2>/dev/null) || return 1
  [ "$ask" = yes ]
}

# Post one review request when the head has neither a review nor a request after its push.
# Returns 1 when it wants to look again after one poll (the bot has not commented on this PR yet).
maybe_request() {
  local since ask head state
  state=$(gh pr view "$PR" --repo "$REPO" --json state --jq .state 2>/dev/null) || state=""
  if [ "$state" != OPEN ]; then
    # A merged PR gets no request, so a head with no review and no request near its push is never
    # reviewed. Stop after two such looks in a row instead of waiting out the limit. A closed PR can
    # reopen, so it keeps the old wait, as does any failed read.
    if [ "$state" = MERGED ] && [ -n "$STOP_UNREQUESTED" ]; then
      if merged_never_reviewed; then
        NO_REVIEW_LOOKS=$(( NO_REVIEW_LOOKS + 1 ))
        if [ "$NO_REVIEW_LOOKS" -ge 2 ]; then
          echo "NO_REVIEW: $REPO#$PR is MERGED and its head $SHA has no Codex review and no @codex review request near its commit date; none is expected"
          exit 1
        fi
      else
        NO_REVIEW_LOOKS=0
      fi
      [ -n "$MERGED_SAID" ] || echo "codex-pr-review-wait: the PR is merged; not posting a review request" >&2
      MERGED_SAID=1
      return 1
    fi
    echo "codex-pr-review-wait: the PR is not open (or its state is unreadable); not posting a review request" >&2
    return 0
  fi
  # Always re-read the head, also when SHA came from the PR at startup: a push since then moved it.
  head=$(gh pr view "$PR" --repo "$REPO" --json headRefOid --jq .headRefOid 2>/dev/null)
  if [ "$head" != "$SHA" ]; then
    echo "codex-pr-review-wait: $SHA is not the PR head (or the head is unreadable); not posting a review request" >&2
    return 0
  fi
  since=$(gh api "repos/$REPO/commits/$SHA" --jq .commit.committer.date 2>/dev/null)
  if ! [[ "$since" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:]{8}Z$ ]]; then
    echo "codex-pr-review-wait: cannot read the commit date; not posting a review request" >&2
    return 0
  fi
  ask=$(printf '%s' "$pages" | request_needed "$SHA" "$since" 2>/dev/null) || ask=""
  if [ "$ask" = wait ] && [ -n "$LAST_LOOK" ]; then ask=yes; fi
  case "$ask" in
    wait) return 1 ;;
    yes) ;;
    no) return 0 ;;
    *) echo "codex-pr-review-wait: cannot read the Codex comments; not posting a review request" >&2; return 0 ;;
  esac
  if gh pr comment "$PR" --repo "$REPO" --body "@codex review" >/dev/null 2>&1; then
    echo "codex-pr-review-wait: posted @codex review on $REPO#$PR (no review or request for $SHA)" >&2
  else
    echo "codex-pr-review-wait: posting @codex review failed; waiting without it" >&2
  fi
  return 0
}

while :; do
  if pages=$(gh api --paginate "repos/$REPO/issues/$PR/comments" 2>/dev/null); then
    state=$(printf '%s' "$pages" | completed_state "$SHA") || state=""
    if [ -z "$REQUEST_DONE" ] && [ -z "$state" ]; then
      REQUEST_DONE=1
      if [ -n "$NO_REQUEST" ]; then :; elif ! maybe_request; then REQUEST_DONE=""; LAST_LOOK=1; fi
    fi
    if [ -n "$state" ]; then
      # A completed review of this head was seen: never stop early after this, even if a later
      # look finds the summary moved to another head.
      REVIEW_SEEN=1 NO_REVIEW_LOOKS=0
      read -r full findings <<< "$state"
      # COMPLETED only after the findings read and parse both succeed; otherwise retry.
      if inline=$(gh api --paginate "repos/$REPO/pulls/$PR/comments" 2>/dev/null) \
         && lines=$(printf '%s' "$inline" | "$PYTHON_BIN" -c '
import json, sys
sha, text = sys.argv[1], sys.stdin.read()
dec, pos = json.JSONDecoder(), 0
while True:
    while pos < len(text) and text[pos].isspace():
        pos += 1
    if pos >= len(text):
        break
    page, pos = dec.raw_decode(text, pos)
    for c in page if isinstance(page, list) else []:
        if ((c.get("user") or {}).get("login") == "chatgpt-codex-connector[bot]"
                and c.get("commit_id") == sha and c.get("in_reply_to_id") is None):
            body = " ".join((c.get("body") or "").split())[:300]
            print("{}:{} {}".format(c.get("path"), c.get("line"), body))
' "$full" 2>/dev/null); then
        echo "COMPLETED $full findings=$findings"
        [ -z "$lines" ] || printf '%s\n' "$lines"
        exit 0
      fi
      echo "codex-pr-review-wait: reading the inline findings failed; retrying" >&2
    fi
  else
    NO_REVIEW_LOOKS=0
    echo "codex-pr-review-wait: reading the PR comments failed; retrying" >&2
  fi
  left=$(( deadline - $(date +%s) ))
  [ "$left" -gt 0 ] || break
  [ "$INTERVAL" -lt "$left" ] && nap="$INTERVAL" || nap="$left"
  sleep "$nap"
done
echo "TIMEOUT: no completed Codex review of $SHA on $REPO#$PR after $MINUTES minute(s)"
exit 1
