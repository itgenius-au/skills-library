#!/usr/bin/env bash
# check() evals its condition later, so the single quotes and $rc are deliberate.
# shellcheck disable=SC2016,SC2034
# Tests for snapshot-review.sh and codex-exec.sh with a stub codex binary (no network).
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL="$(cd "$HERE/../.." && pwd)"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
fail=0
check() { if eval "$2"; then echo "ok   $1"; else echo "FAIL $1"; fail=1; fi; }

# Stub codex: prints its own argv; exits 1 with the ChatGPT-account error when STUB_UNSUPPORTED=1.
cat > "$WORK/codex" <<'STUB'
#!/usr/bin/env bash
echo "STUB ARGS: $*"
if [ "${STUB_UNSUPPORTED:-0}" = 1 ]; then
  echo "ERROR: The 'x' model is not supported when using Codex with a ChatGPT account."
  exit 1
fi
STUB
chmod +x "$WORK/codex"
export CODEX_BIN="$WORK/codex"

R="$WORK/repo"
git init -q "$R"
git -C "$R" -c user.email=t@example.com -c user.name=t commit -q --allow-empty -m base
echo hi > "$R/a.txt"; git -C "$R" add a.txt
git -C "$R" -c user.email=t@example.com -c user.name=t commit -q -m change
echo "review this" > "$WORK/prompt.md"

# 1. No --ref: must not die on an empty REFS array under set -u (bash 3.2).
"$SKILL/snapshot-review.sh" --repo "$R" --sha HEAD --base HEAD~1 --prompt-file "$WORK/prompt.md" \
  --out "$WORK/out1.txt" > "$WORK/log1.txt" 2>&1; rc=$?
check "no --ref exits 0" '[ "$rc" -eq 0 ]'
check "no --ref has no unbound-variable error" '! grep -q "unbound variable" "$WORK/log1.txt"'
check "default model is passed to codex" 'grep -q -- "-m gpt-6-astra" "$WORK/out1.txt"'

# 2. --model is passed through to codex-exec.sh.
"$SKILL/snapshot-review.sh" --repo "$R" --sha HEAD --base HEAD~1 --prompt-file "$WORK/prompt.md" \
  --out "$WORK/out2.txt" --model gpt-5.6-sol > /dev/null 2>&1
check "--model reaches codex" 'grep -q -- "-m gpt-5.6-sol" "$WORK/out2.txt"'

# 3. --ref still copies the directory.
mkdir -p "$WORK/refdir"; echo r > "$WORK/refdir/r.txt"
"$SKILL/snapshot-review.sh" --repo "$R" --sha HEAD --base HEAD~1 --prompt-file "$WORK/prompt.md" \
  --out "$WORK/out3.txt" --ref "$WORK/refdir" > "$WORK/log3.txt" 2>&1; rc=$?
check "--ref run exits 0" '[ "$rc" -eq 0 ]'

# 4. Unsupported model on a ChatGPT account: non-zero exit and a clear hint.
STUB_UNSUPPORTED=1 "$SKILL/codex-exec.sh" --mode review --dir "$WORK" -- "x" \
  > "$WORK/out4.txt" 2> "$WORK/err4.txt"; rc=$?
check "unsupported model exits with codex's own code" '[ "$rc" -eq 1 ]'
check "unsupported model prints the fallback hint" 'grep -q "CODEX-MODEL-UNSUPPORTED" "$WORK/err4.txt"'

exit "$fail"
