#!/usr/bin/env bash
# Integration: the bulk sync must (a) SKIP transcripts from an excluded project and (b) REDACT
# secrets in the batch it uploads. Runs the real sync-transcripts-to-bq.sh over a fake
# ~/.claude/projects with a mock bq that captures the exact NDJSON handed to `bq load`.
set -uo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SV="$(cd "$DIR/.." && pwd)"
fail=0

SCRATCH="$(mktemp -d)"
trap 'rm -rf "$SCRATCH"' EXIT

export HOME="$SCRATCH/home"
# The excluded project's real path has a HYPHEN (secret-proj). Its cache key reconstructs to
# /home/alex/secret/proj (wrong), so the exclude MUST use the transcript's own cwd to match.
mkdir -p "$HOME/.claude/projects/-home-alex-secret-proj" "$HOME/.claude/projects/-home-alex-normal"

# A project whose cwd does NOT match an exclude glob but whose LOSSY reconstruction WOULD - it must
# still upload (cwd is authoritative; reconstruction must not falsely exclude it).
mkdir -p "$HOME/.claude/projects/-work-secret-project"

UUID_SECRET="11111111-1111-4111-8111-111111111111"   # lives in the EXCLUDED (hyphenated) project
UUID_NORMAL="22222222-2222-4222-8222-222222222222"   # normal project, content has a secret
UUID_RECON="33333333-3333-4333-8333-333333333333"    # recon matches an exclude glob, cwd does not
printf '%s\n' '{"type":"user","timestamp":"2026-08-01T00:00:00.000Z","cwd":"/home/alex/secret-proj","message":{"role":"user","content":"excluded-secret-project prompt"}}' \
  > "$HOME/.claude/projects/-home-alex-secret-proj/$UUID_SECRET.jsonl"
printf '%s\n' '{"type":"user","timestamp":"2026-08-01T00:00:00.000Z","cwd":"/home/alex/normal","message":{"role":"user","content":"my key AIzaSyA1234567890abcdefghijklmnopqrstuvw here"}}' \
  > "$HOME/.claude/projects/-home-alex-normal/$UUID_NORMAL.jsonl"
printf '%s\n' '{"type":"user","timestamp":"2026-08-01T00:00:00.000Z","cwd":"/work/secret-project","message":{"role":"user","content":"legit work project"}}' \
  > "$HOME/.claude/projects/-work-secret-project/$UUID_RECON.jsonl"

# Config: enabled; exclude the hyphenated project by its real path AND a glob that only the lossy
# reconstruction of the third project would match. Redaction default ON.
printf '%s\n' '{ "gcp": {"personal_project":"example-project"}, "logging": {"enabled":true, "exclude_project_globs":["/home/alex/secret-proj","/work/secret/project"]} }' > "$SCRATCH/cfg.json"
export SESSION_VAULT_CONFIG="$SCRATCH/cfg.json"

export CAPTURE="$SCRATCH/loaded.ndjson"
mkdir -p "$SCRATCH/bin"
cat > "$SCRATCH/bin/bq" <<'EOF'
#!/usr/bin/env bash
mode=""; for a in "$@"; do case "$a" in query) mode=query;; load) mode=load;; esac; done
if [ "$mode" = query ]; then echo "session_id"; exit 0; fi   # header only -> no existing sessions
if [ "$mode" = load ]; then cp "${@: -1}" "$CAPTURE" 2>/dev/null; exit 0; fi
exit 0
EOF
chmod +x "$SCRATCH/bin/bq"

PATH="$SCRATCH/bin:$PATH" bash "$SV/sync-transcripts-to-bq.sh" > "$SCRATCH/out.log" 2>&1 || true

if [ ! -f "$CAPTURE" ]; then
  echo "FAIL: bq load was never called (nothing uploaded)"; cat "$SCRATCH/out.log"; fail=1
else
  echo "--- excluded project's session is NOT uploaded ---"
  grep -q "$UUID_SECRET" "$CAPTURE" && { echo "FAIL: excluded session $UUID_SECRET was uploaded"; fail=1; }
  echo "--- normal session IS uploaded ---"
  grep -q "$UUID_NORMAL" "$CAPTURE" || { echo "FAIL: normal session missing from upload"; fail=1; }
  echo "--- reconstruction does NOT falsely exclude (cwd authoritative) ---"
  grep -q "$UUID_RECON" "$CAPTURE" || { echo "FAIL: project wrongly excluded by lossy reconstruction"; fail=1; }
  echo "--- the secret is redacted in the uploaded batch ---"
  grep -q 'AIzaSyA1234567890' "$CAPTURE" && { echo "FAIL: raw API key reached the upload"; fail=1; }
  grep -q '\[REDACTED-gcp-key\]' "$CAPTURE" || { echo "FAIL: redaction marker missing"; fail=1; }
fi

if [ "$fail" -eq 0 ]; then
  echo "PASS: sync privacy (excluded project skipped; secrets redacted before upload)"
else
  exit 1
fi
