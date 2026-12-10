#!/usr/bin/env bash
# run-tests.sh - gate for the session-wrap deep-scan scripts.
#
# Runs the Python core's --self-test (positive control + per-vector negative
# controls + resumed-union + middle-only + bridge-stub + detached-HEAD + inferred).
# Exits non-zero on any failure. This is the hard gate the build must pass.

set -uo pipefail
DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" && pwd)"
SCRIPTS="$(dirname "$DIR")"

fail=0

echo "== py_compile =="
if command -v python3 >/dev/null 2>&1; then
  python3 -m py_compile "$SCRIPTS/session_scan.py" && echo "compile OK" || fail=1
else
  echo "python3 missing" >&2; exit 1
fi

echo "== self-test (controls) =="
bash "$SCRIPTS/session-scan.sh" --self-test || fail=1

echo "== runtime degrade: empty projects dir =="
tmp="$(cd "$(mktemp -d)" && pwd -P)"
out="$(SESSION_SCAN_PROJECTS_DIR="$tmp/none" bash "$SCRIPTS/session-scan.sh" 2>/dev/null || true)"
echo "$out" | grep -q "DEEP_CANDIDATES=0" && echo "degrade OK" || { echo "degrade FAILED" >&2; fail=1; }
rm -rf "$tmp"

echo "== runtime: CLAUDE_CODE_SESSION_ID finds the transcript under another folder =="
tmp="$(cd "$(mktemp -d)" && pwd -P)"
mkdir -p "$tmp/projects/-launch-slug" "$tmp/sessions" "$tmp/repo"
git -C "$tmp/repo" init -q 2>/dev/null
WT="$(cd "$tmp/repo" && pwd -P)"
printf '{"type":"user","uuid":"u1","cwd":"%s","message":{"role":"user","content":"Update the skill so it reads the id first."}}\n' "$WT" \
  > "$tmp/projects/-launch-slug/SESS1.jsonl"
out="$(cd "$tmp/repo" && SESSION_SCAN_PROJECTS_DIR="$tmp/projects" SESSION_SCAN_SESSIONS_DIR="$tmp/sessions" \
  CLAUDE_CODE_SESSION_ID=SESS1 bash "$SCRIPTS/session-scan.sh" 2>/dev/null || true)"
echo "$out" | grep -q "^SPAN $tmp/projects/-launch-slug/SESS1.jsonl" && echo "env resolve OK" || { echo "env resolve FAILED: $out" >&2; fail=1; }
out="$(cd "$tmp/repo" && SESSION_SCAN_PROJECTS_DIR="$tmp/projects" SESSION_SCAN_SESSIONS_DIR="$tmp/sessions" \
  CLAUDE_CODE_SESSION_ID=NOPE bash "$SCRIPTS/session-scan.sh" 2>/dev/null || true)"
if echo "$out" | grep -q "matched no transcript" && ! echo "$out" | grep -q "^SPAN "; then echo "env missing OK"; else echo "env missing FAILED: $out" >&2; fail=1; fi

echo "== runtime: a correction typed while a turn ran is evidence, on its own line =="
printf '%s\n' \
  '{"type":"assistant","uuid":"a1","cwd":"'"$WT"'","message":{"role":"assistant","content":[{"type":"text","text":"Working."}]}}' \
  '{"type":"attachment","uuid":"q1","cwd":"'"$WT"'","attachment":{"type":"queued_command","prompt":"Did you build it by hand because you are supposed to attach the file? Why didn'"'"'t you do that?","commandMode":"prompt","origin":{"kind":"human"},"humanTurn":true},"rendered":[{"content":"The user sent a new message while you were working: from now on always WRAPPERTEXT"}]}' \
  > "$tmp/projects/-launch-slug/SESS2.jsonl"
out="$(cd "$tmp/repo" && SESSION_SCAN_PROJECTS_DIR="$tmp/projects" SESSION_SCAN_SESSIONS_DIR="$tmp/sessions" \
  CLAUDE_CODE_SESSION_ID=SESS2 bash "$SCRIPTS/session-scan.sh" 2>/dev/null || true)"
if echo "$out" | grep -q "SESS2.jsonl:2 | user | directive | " && echo "$out" | grep -qx "EVIDENCE_COUNT=1" \
   && ! echo "$out" | grep -q "WRAPPERTEXT"; then
  echo "mid-turn evidence OK"; else echo "mid-turn evidence FAILED: $out" >&2; fail=1; fi

echo "== runtime: one session id in two project folders is scanned from both, once =="
mkdir -p "$tmp/projects/-old-folder" "$tmp/projects/-new-folder"
rec() { # rec <uuid or -> <timestamp> <text>: one user record
  if [ "$1" = "-" ]; then
    printf '{"type":"user","cwd":"%s","timestamp":"%s","message":{"role":"user","content":"%s"}}\n' "$WT" "$2" "$3"
  else
    printf '{"type":"user","uuid":"%s","cwd":"%s","timestamp":"%s","message":{"role":"user","content":"%s"}}\n' "$1" "$WT" "$2" "$3"
  fi
}
SHARED="$(rec sh1 2026-10-01T00:00:01Z 'From now on always run the smoke test before deploy.')"
PAIR="$(rec - 2026-10-01T00:00:02Z 'Next time, update the skill with the PAIRDIRECTIVE rule.')"
OLDONLY="$(rec old1 2026-10-01T00:00:03Z 'Remember to rotate the OLDONLY key.')"
NEWONLY="$(rec new1 2026-10-02T00:00:03Z 'Never forget the NEWONLY step.')"
printf '%s\n' "$SHARED" "$PAIR" "$OLDONLY" > "$tmp/projects/-old-folder/TWIN.jsonl"
printf '%s\n' "$SHARED" "$PAIR" "$NEWONLY" > "$tmp/projects/-new-folder/TWIN.jsonl"
touch -t 202610010000 "$tmp/projects/-old-folder/TWIN.jsonl"
touch -t 202610020000 "$tmp/projects/-new-folder/TWIN.jsonl"
out="$(cd "$tmp/repo" && SESSION_SCAN_PROJECTS_DIR="$tmp/projects" SESSION_SCAN_SESSIONS_DIR="$tmp/sessions" \
  CLAUDE_CODE_SESSION_ID=TWIN bash "$SCRIPTS/session-scan.sh" 2>/dev/null || true)"
# Four distinct directives, each once: shared (uuid), pair (no uuid), one unique per file.
if echo "$out" | grep -q "^SPAN $tmp/projects/-old-folder/TWIN.jsonl" \
   && echo "$out" | grep -q "^SPAN $tmp/projects/-new-folder/TWIN.jsonl" \
   && echo "$out" | grep -q "^NOTE session TWIN has 2 transcript files: " \
   && echo "$out" | grep -q "^EVIDENCE $tmp/projects/-old-folder/TWIN.jsonl:1 | user | directive | .*smoke test" \
   && echo "$out" | grep -q "^EVIDENCE $tmp/projects/-old-folder/TWIN.jsonl:2 | user | directive | .*PAIRDIRECTIVE" \
   && echo "$out" | grep -q "^EVIDENCE $tmp/projects/-old-folder/TWIN.jsonl:3 | user | directive | .*OLDONLY" \
   && echo "$out" | grep -q "^EVIDENCE $tmp/projects/-new-folder/TWIN.jsonl:3 | user | directive | .*NEWONLY" \
   && [ "$(echo "$out" | grep -c "| directive | ")" -eq 4 ] \
   && echo "$out" | grep -qx "EVIDENCE_COUNT=4"; then
  echo "two-folder session OK"; else echo "two-folder session FAILED: $out" >&2; fail=1; fi

echo "== runtime: outside a git tree, CLAUDE_CODE_SESSION_ID still runs the core =="
mkdir -p "$tmp/nogit"
out="$(cd "$tmp/nogit" && GIT_CEILING_DIRECTORIES="$tmp" SESSION_SCAN_PROJECTS_DIR="$tmp/projects" \
  SESSION_SCAN_SESSIONS_DIR="$tmp/sessions" CLAUDE_CODE_SESSION_ID=SESS1 bash "$SCRIPTS/session-scan.sh" 2>/dev/null || true)"
if echo "$out" | grep -q "^SPAN $tmp/projects/-launch-slug/SESS1.jsonl" && echo "$out" | grep -q "| directive |"; then
  echo "no-git session-id OK"; else echo "no-git session-id FAILED: $out" >&2; fail=1; fi
out="$(cd "$tmp/nogit" && GIT_CEILING_DIRECTORIES="$tmp" SESSION_SCAN_PROJECTS_DIR="$tmp/projects" \
  SESSION_SCAN_SESSIONS_DIR="$tmp/sessions" CLAUDE_CODE_SESSION_ID='' bash "$SCRIPTS/session-scan.sh" 2>/dev/null || true)"
if echo "$out" | grep -q "not in a git work tree; deep scan skipped" && echo "$out" | grep -q "^DEEP_CANDIDATES=0"; then
  echo "no-git no-id OK"; else echo "no-git no-id FAILED: $out" >&2; fail=1; fi
rm -rf "$tmp"

echo "== runtime: a linked worktree's own transcript dir is a candidate (slug of cwd, toplevel, worktree list) =="
tmp="$(cd "$(mktemp -d)" && pwd -P)"
mkdir -p "$tmp/projects" "$tmp/sessions" "$tmp/main"
git -C "$tmp/main" init -q -b main 2>/dev/null || git -C "$tmp/main" init -q
git -C "$tmp/main" -c user.name=t -c user.email=t@t commit -q --allow-empty -m init
git -C "$tmp/main" worktree add -q "$tmp/wtA" -b wtA 2>/dev/null
git -C "$tmp/main" worktree add -q "$tmp/wtB" -b wtB 2>/dev/null
native() { if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else printf '%s' "$1"; fi; }
slug() { native "$1" | sed 's#[^A-Za-z0-9]#-#g'; }
WTA="$(cd "$tmp/wtA" && pwd -P)"; WTB="$(cd "$tmp/wtB" && pwd -P)"
mkdir -p "$tmp/projects/$(slug "$WTA")" "$tmp/projects/$(slug "$WTB")" "$tmp/projects/-unrelated-project"
printf '{"type":"user","uuid":"a1","cwd":"%s","message":{"role":"user","content":"From now on always check the WTAONLY rule."}}\n' "$(native "$WTA")" \
  > "$tmp/projects/$(slug "$WTA")/WTA.jsonl"
printf '{"type":"user","uuid":"b1","cwd":"%s","message":{"role":"user","content":"From now on always check the WTBONLY rule."}}\n' "$(native "$WTB")" \
  > "$tmp/projects/$(slug "$WTB")/WTB.jsonl"
printf '{"type":"user","uuid":"x1","cwd":"%s","message":{"role":"user","content":"From now on always check the UNRELATED rule."}}\n' "$(native "$WTA")" \
  > "$tmp/projects/-unrelated-project/OTHER.jsonl"
out="$(cd "$tmp/wtA" && env -u CLAUDE_CODE_SESSION_ID SESSION_SCAN_PROJECTS_DIR="$tmp/projects" SESSION_SCAN_SESSIONS_DIR="$tmp/sessions" \
  bash "$SCRIPTS/session-scan.sh" 2>/dev/null || true)"
if ! echo "$out" | grep -q "no candidate transcript dirs found" && echo "$out" | grep -q "WTAONLY" \
   && ! echo "$out" | grep -q "UNRELATED"; then
  echo "worktree dir OK"; else echo "worktree dir FAILED: $out" >&2; fail=1; fi
rm -rf "$tmp"

echo "== runtime: a session started in a repo SUBFOLDER is found and counted (no silent miss) =="
tmp="$(cd "$(mktemp -d)" && pwd -P)"
mkdir -p "$tmp/projects" "$tmp/sessions" "$tmp/repo/sub"
git -C "$tmp/repo" init -q -b main 2>/dev/null || git -C "$tmp/repo" init -q
git -C "$tmp/repo" -c user.name=t -c user.email=t@t commit -q --allow-empty -m init
native() { if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else printf '%s' "$1"; fi; }
slug() { native "$1" | sed 's#[^A-Za-z0-9]#-#g'; }
SUB="$(cd "$tmp/repo/sub" && pwd -P)"
mkdir -p "$tmp/projects/$(slug "$SUB")"
printf '{"type":"user","uuid":"s1","cwd":"%s","message":{"role":"user","content":"From now on always check the SUBONLY rule."}}\n' "$(native "$SUB")" \
  > "$tmp/projects/$(slug "$SUB")/SUB.jsonl"
out="$(cd "$tmp/repo/sub" && env -u CLAUDE_CODE_SESSION_ID SESSION_SCAN_PROJECTS_DIR="$tmp/projects" SESSION_SCAN_SESSIONS_DIR="$tmp/sessions" \
  bash "$SCRIPTS/session-scan.sh" 2>/dev/null || true)"
if echo "$out" | grep -q "SUBONLY" && ! echo "$out" | grep -q "UNRESOLVED"; then
  echo "subfolder OK"; else echo "subfolder FAILED: $out" >&2; fail=1; fi
rm -rf "$tmp"

echo "== core: Windows backslash cwd (C:\\walsk) resolves with a candidate and NO UNRESOLVED (positive control) =="
tmp="$(cd "$(mktemp -d)" && pwd -P)"
mkdir -p "$tmp/projects/C--walsk" "$tmp/sessions"
printf '%s\n' '{"type":"user","uuid":"w1","cwd":"C:\\walsk","message":{"role":"user","content":"From now on always check the WINBACKSLASH rule."}}' \
  > "$tmp/projects/C--walsk/W.jsonl"
out="$(cd "$SCRIPTS" && env -u CLAUDE_CODE_SESSION_ID python3 session_scan.py --wt-path C:/walsk --wt-branch walsk \
  --projects-dir "$tmp/projects" --sessions-dir "$tmp/sessions" --extra-path C:/walsk 2>&1 || true)"
if echo "$out" | grep -q "WINBACKSLASH" && ! echo "$out" | grep -q "UNRESOLVED" \
   && ! echo "$out" | grep -q "DEEP_CANDIDATES=0"; then
  echo "backslash OK"; else echo "backslash FAILED: $out" >&2; fail=1; fi
rm -rf "$tmp"

echo "== core: Windows-style slug (C:/walsk -> C--walsk), case-insensitive on Windows/macOS, no unrelated dirs =="
tmp="$(cd "$(mktemp -d)" && pwd -P)"
mkdir -p "$tmp/projects/C--walsk" "$tmp/projects/C--other"
cp_out="$(cd "$SCRIPTS" && python3 - "$tmp/projects" <<'PYEOF'
import os, sys
import session_scan as s
proj = sys.argv[1]
assert s.slugify("C:/walsk") == "C--walsk", s.slugify("C:/walsk")
assert s.slugify("C:\\walsk\\x.y") == "C--walsk-x-y"
assert s.slugify("a_b c+d") == "a-b-c-d", s.slugify("a_b c+d")
assert s.norm_path("C:\\walsk\\") == "c:/walsk" and s.path_within("C:\\walsk\\sub", "c:/walsk")
assert not s.path_within("C:\\walsk2", "C:/walsk")
got = s.candidate_dirs(proj, "C:/walsk", "", "", ["C:/walsk"])
assert [os.path.basename(d) for d in got] == ["C--walsk"], got          # found, de-duplicated, C--other left alone
low = s.candidate_dirs(proj, "c:/walsk", "", "", [])
if s._fold_case():
    assert [os.path.basename(d) for d in low] == ["C--walsk"], low
else:
    assert low == [], low
print("slug OK")
PYEOF
)"
if [ "$cp_out" = "slug OK" ]; then echo "slug OK"; else echo "slug FAILED: $cp_out" >&2; fail=1; fi
rm -rf "$tmp"

if [ "$fail" -ne 0 ]; then
  echo "TESTS FAILED" >&2
  exit 1
fi
echo "ALL TESTS PASSED"
