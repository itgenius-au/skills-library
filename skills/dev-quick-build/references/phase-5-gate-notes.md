# Phase 5: gate notes

On Node 25 or later, run vitest with jsdom as `NODE_OPTIONS=--no-experimental-webstorage npm test`.
Node's own `localStorage` global hides jsdom's, so every test that touches storage fails with
"Cannot read properties of undefined (reading 'getItem')". A flag on `node` alone does not reach
the vitest workers. Check `node --version` and the CI Node version before you treat a mass storage
failure as your change.

**Run the suite as CI does, and prove a "pre-existing" red.** Give the test runner (or a builder) the
CI workflow's exact commands: every test folder, the same flags. A green from a run that skipped part
of CI is not proof. Before you call a failure pre-existing or blame machine load (`uptime`), run the failing
files alone, then the same command on an unmodified base on the same machine, from ONE scratchpad script
run by its literal path (`git worktree add --detach <tmp> origin/<base>`, the run with `node_modules`
symlinked read-only, `git worktree remove <tmp>`). Diff the failing test names; if the same failures occur
there, record both results and let CI decide. Never raise per-test timeouts to pass a loaded run.

If your change altered anything a machine-checked docs/fact artifact describes (endpoints,
migration/schema head, scheduled jobs, page-access columns, etc.), regenerate that artifact
before running the full suite - a stale one fails a drift test unrelated to your change and
reads as a surprise red instead of an expected step.

**Old values after a rule change.** When the change removes or flips a rule or default (a payment term,
a switch's default), grep the whole repo for the old value before the first review: `docs/`,
`docs/plans/` runbooks, skill text, script `--help` text and test names. Fix each hit or add a
supersede note, and list the hits in the runbook. (Otherwise an adversarial pass keeps finding the
stale text, a different file each round.)

**Resolve the toolchain at run time, before the first test or gate command (the Phase 4 red run included; any repo, any machine).** Read each value on this
machine, never from an old runbook, and record it in the Build log. For `uv`: `command -v uv`, else look in the folders its installers use (`~/.local/bin`, `~/.cargo/bin`, Homebrew) and check the file runs; call it by that absolute path; none found = stop, as for a gate that cannot run. For Python: `.python-version` if present (`uv` reads it); else take `X.Y` from the production image's Python tag (`FROM python:X.Y`, `uv:pythonX.Y`) or the CI setup step and pass `--python X.Y` to every `uv run` (without it `uv` picks the newest interpreter, which may differ from production); no version anywhere = stop and ask. For cache: when `uv cache dir` is not writable by you, set `UV_CACHE_DIR` to a folder you own before the first run. If your harness refuses inline `PATH=... cmd` prefixes, use `env VAR=value <absolute tool path> ...` or put longer setup in a scratch script run by its literal path. Never export `GIT_AUTHOR_*` or `GIT_COMMITTER_*` for the whole suite (it can turn git-hygiene tests red); a suite red only under a wrapper is re-run alone without it before you blame the change.

**Mutation testing runs on a copy.** If you run a mutation pass, run it on a plain copy of the
checkpoint with its own virtualenv, never in the build worktree. An in-place pass rewrites source
files, so it cannot overlap the full suite or a review, and a review that reads mutated source reports
false findings. Decide KILLED or SURVIVED from the suite's result (its exit code, or new FAIL lines
against the clean run), not from a single test name you expect to fail. Count a mutant only after
`git diff` (or a `cmp` against the clean file) shows it changed the file: a regex anchored at `^`
can miss an indented line so the "mutant" stays clean and reads as SURVIVED. Never use `git checkout -- <file>`
to restore a file that holds uncommitted work. A test for a query built as a `UNION ALL` of several
sources must assert the full predicate (time bound, filters) in EVERY branch, not only that each table
appears: check it with a mutant that drops one branch's bound.

**A flaky-test fix pins the clock.** When a test compares a value computed at import or collection time
with the live clock, the fix loads the code under a pinned clock at two instants either side of the
boundary and never reads the live clock. Ask the reviewer: does the fix still read the real clock?

**Split a full pytest run by file list, and check each part ran.** A letter glob with no match (for
example `tests/test_j*.py`) reaches pytest as a literal path: the part stops at once with
`ERROR: file or directory not found` and runs no tests, so a part that ends in under a second is not a pass.
Build each part's list in a small script with `shopt -s nullglob`, add the subfolder tests
(`find tests -mindepth 2 -name 'test_*.py'`), print the file count, and check that the counts add up to the whole suite.

**Before you speed up a slow test run, compare its wall time with its CPU time.** Time the slowest
suite with per-line timestamps (`env PS4='+ $EPOCHREALTIME ${LINENO} ' bash -x <suite>`; `EPOCHREALTIME`
needs bash 5, so it prints blank on stock macOS bash). A suite that uses little CPU waits on timers or
sleeps, and splitting the run does not make it faster: it sets the floor of the slowest shard. Remove
the profiler's `PS4` before you judge a FAIL: a suite that runs `bash -x` itself inherits it.

**When you split a required CI check into parallel jobs:** keep a final job with the required check's
name, set it to `if: always()`, and make it fail unless every other job passed. Let a suite's shard
depend only on its own name, never on its place in the list: a failed `find` in one job then cannot move
another suite into a gap. Add a test that the shards together run every suite exactly once.

**A build that changes CI or the test harness: let the PR's own runs be the proof.** Once local tests
pass, open the PR early and read its own CI runs, rather than reproducing all of CI locally: workflow
changes run on the CI host anyway, and each push gives a fresh run to measure. Put the deploy-record
line in the build PR as PENDING, so the merge needs only a one-line PENDING-to-LIVE follow-up.
