# Changing the vault scripts: prove nothing is dropped

The hooks hide their errors by design, so a broken change looks exactly like a working one. Any
change to a vault writer (the two hooks, the syncers, `lib/parse-transcript.jq`, `_vault.py
--shell-env`, or what setup installs) must prove that it stores every record the old code stored.
Green unit tests are not that proof: a capture path with no test fixture can drop rows for months.

The default is to keep everything. A transcript record type that is not stored must be on an explicit, reviewed skip list with a reason, and adding to it needs the owner's OK.

**Isolate every run first.** The hooks read their table and offset folder from the config only
(`_vault.py --shell-env` overwrites the config-derived values: project, dataset, table, gcloud
config, offset folder; `VAULT_DRY_RUN` is not one of them, so it still works from the environment).
So run each hook under a scratch
config: `SESSION_VAULT_CONFIG=<scratch>/cfg.json`, with `logging.bq_dataset` set to the scratch dataset and
`logging.offset_state_dir` set to an empty scratch folder, as `scripts/tests/test_hooks.sh` does.
Give each run its own session id (hex only) and a fresh offset folder. Never run the harness on your
default config: a session the vault already logged has an offset at its end, so the Stop hook prints
nothing, and a real run would write into your real vault.

Do all four steps, and record the results in the build's runbook.

1. **Per record type, old against new, dry run.** Run the old and the new Stop hook with
   `VAULT_DRY_RUN=1` over about 25 real transcripts. Each hook prints a `[dry-run]` header line, then
   the rows it would insert; skip the header. Classify every input line by record type (`type`, and
   the content block kinds for `user` and `assistant` lines), map each output row back to its line by
   `uuid`, and compare rows per type. No record type may lose rows, and every row should be identical
   unless the change means to alter it. The prompt hook writes one row with no `uuid`: compare it
   whole, ignoring its timestamp.
2. **Real inserts, before the merge.** From a copy of the skill's folder, install the new scripts into a scratch folder with
   setup's own functions: cut `install_scripts` (and any setup step the change adds) out of
   `setup-vault.sh` with `sed -n '/^install_scripts() {/,/^}/p'`, source it, and set `DIR`
   and `INSTALL_DIR` to scratch values, as `tests/test_install_scripts.sh` does. Never run
   `setup-vault.sh` itself for this check: it rewrites your live install, hooks and scheduler. Run both hooks with
   real inserts into a scratch dataset (a new dataset in a project you own; creating it is a data
   write, so get the owner's OK first). Anti-join the `uuid`s the Stop hook's dry run selects against
   the rows that landed: MISSING must be 0, and the session's offset must reach the last transcript
   line. Check the prompt hook's row by `session_id`, `role` and `content`. Run the hooks with the
   environment the change is about (for example the scheduler's PATH, not your terminal's).
3. **Positive control.** Run the SAME harness, with a fresh session id and offset folder, on the old
   scripts. It must show the failure the change fixes. A "0 missing" without a control that reports a
   loss is not a result. When the change fixes no drop (a refactor), make the control lose a row on
   purpose instead (for example hide `bq` from its PATH, with no `logging.cloudsdk_bin` in the
   control's scratch config, which would put `bq` back) and confirm the harness reports it. (For example:
   under a restricted Linux cron PATH with the Cloud SDK in `/snap/bin`, without `logging.cloudsdk_bin`,
   a hook could fail to find `bq` and store 0 records.)
4. **After the rollout.** Repeat step 2 from the refreshed plugin cache (copy the cache's `skills/`
   folder to a temp folder first; never write into the cache), with the control again.

Never delete or rewrite vault rows to make a check pass. Leave the scratch dataset in place.

**Commit before you edit an installed hook.** An installed hook or syncer is a live capture path. Commit the current version first, so a bad edit can be rolled back and the old behaviour compared.

Any other delete or rewrite of vault rows needs a dry run and the owner's go. A data-loss path found in review (a record type dropped, an offset advanced past unstored rows) is a must-fix, not a follow-up.

**Reading a FAIL from a zero-missing or completeness check.** A gap younger than the next flush or bulk sync
is expected: rows arrive at the next Stop event, the daily flush, or the daily sync. Wait for that run, then
check again before you call the gap real (a check run before the scheduled flush can fail on timing alone).

## Lessons

- **Never number transcript lines inside jq.** jq 1.7 reads input in 4,095-byte pieces. In `-R` mode it breaks a multi-byte UTF-8 character that straddles a piece boundary (an em dash can become two U+FFFD), and in normal mode `input_line_number` is one short for a line of exactly k x 4,095 bytes. Number lines outside jq (`awk`, or Python that decodes with `errors="replace"`), and keep a field-by-field old-vs-new compare in the completeness check.
- **A structured redaction filter must never mask less than the plain text scan.** When redaction moves from a regex over the JSON text to a walk of the decoded JSON, run the old text scan on the re-encoded output as a final pass. The walk does not see JSON member names, and `json.loads` keeps only the last of duplicate member names, so both can hide secrets that the plain text scan masks. Test with hostile shapes: a key after an escaped newline, a key as a member name, duplicate members, JSON text nested in a value, a private key split over several blocks, a bearer token with `\/` and `\\\/`.
- **Re-run setup after updating scripts.** Installed hooks run the copy in `~/.claude/session-vault/`, so updates to the skill's scripts reach an existing install only after re-running `setup-vault.sh`.
- **A valid live check needs post-change tool lines.** The Stop hook writes when a session run ends, so judge after the daily flush, not minutes after a refresh. For zero-missing, pick a session whose transcript has tool-result lines after the refresh time; an older session that was only touched proves nothing. In an aggregate, filter to main-session tool rows before you compare sizes with the 65,536-byte cap: subagent rows are not capped.
