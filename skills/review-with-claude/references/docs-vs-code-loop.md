# Docs-vs-code loop: review a skill's operator docs until a round finds nothing

Use this when the user asks for docs that "work on paper" with zero errors: a skill's `SKILL.md` and its runbooks, guides and troubleshooting must match what its scripts really print, accept and do. It is a loop of Fable code-mode reviews pointed at the docs, plus a fresh reader. It is not a new mode of the wrapper.

The bar for this loop is zero doc errors, so every docs finding is fixed, not only the must-fix ones (`review-swarm`, must-fix rule). That is why the loop has its own cap (Bound, below).

## Files

- **The loop file:** the build's runbook when the loop runs inside a build, else `<SCRATCH>/docs-loop.md`. It holds the budget table and the open items the user accepted, each with its date. Never write either into the skill under review.
- **The operator runbook:** the doc the cold reader walks, inside the skill under review.

## One round

1. **Snapshot the head.** Run `review-swarm`'s `scripts/snapshots.sh <repo> <slug> <sha> <scratch> fable`. It makes one detached worktree at `<repo>/.claude/worktrees/review-<slug>-fable`. If the script fails on your host, run `git worktree add --detach <that path> <sha>` yourself.
2. **Fable, docs against code.** Write both preambles from `SKILL.md`, the `MODEL:` line, and the final-message and host-hook lines, then this docs instruction (not the code-mode focus list): treat the docs as unverified claims; check every documented command line, option, result word, quoted message, exit code and next step against the scripts, with `file:line` on both sides; report two docs that contradict each other, a step that cannot be done as written, and anything unsafe; first confirm each fix from the last round; end with exactly `No findings.` when clean. Also list the open items the user has accepted (from the loop file), so they are not reported again. Only the user accepts an open item. Run it in the background:

   ```bash
   <SKILL_DIR>/fable-exec.sh --dir <snapshot path> --diff-range <RANGE> --timeout 900 --prompt-file <SCRATCH>/fable-prompt.txt > <SCRATCH>/fable-out.txt 2>&1
   ```

   `<RANGE>` is `<base>..<sha>` in round 1, where `<base>` is the sha that `git merge-base origin/main <sha>` prints (run it as its own command and paste the sha), and `<previous round's sha>..<sha>` after that. Fable still reads the rest of the docs and scripts itself.
3. **A cold reader, in parallel.** One fresh, read-only agent (no Bash, Edit or Write), with no context from this session, reads the docs at the snapshot's absolute path. It walks the operator runbook from its first step to its last, and rates each gap `STOP` (cannot go on), `SLOW` (can go on, but loses time) or `MINOR`. Give it the accepted open items too; they are not findings. It ends with exactly `No STOP or SLOW findings.` when clean.
4. **Read the script before you change a word.** If the script does what the skill intends, correct the doc. If the script is wrong, fix the script and its test, and leave the doc. Never change both for one finding.
5. **Fix everything in one batch.** After both legs have reported, remove the snapshot (`git worktree remove --force <snapshot path>`), because a gate that scans the tree fails on it. Then re-run the skill's tests, commit, and start the next round on the new commit. Do not edit the tree while a test run or a builder works in it.

When the skill already has a test that checks quoted messages or documented command lines, add each closed finding to it as a case. Do not write new tests for the loop.

## A run that is not a round

A Fable run with no `MODEL:` line, a `::FABLE-NOAUTH::` or a `::FABLE-TIMEOUT::` is a failed leg, not a round, and never counts as `No findings.` Fix the sign-in route and retry, or re-run once with a smaller scope or a longer `--timeout`. The retry reuses the counted round (no new `add`). Allow at most 2 retries per round. If Fable still cannot run, stop and report: a cold read alone is not a round. A cold read that does not reach the last step, or has no closing line, is failed the same way.

## Stop rule

Stop when Fable says `No findings.` and the latest cold read says `No STOP or SLOW findings.` Fix the cold read's `MINOR` points in that last batch with no further round, but only wording that changes no command line, option, exit code or quoted message. Any other change takes a round.

## Bound

This loop is an exception to the review budget (`review-swarm`, "Review budget"), so it needs a cap. Run `review_budget.py init <the loop file> --budget <the cap the user names>`. When the user names no cap, use 6, the same as the `dev-auto-build` review budget. Never set more than 8 without user approval. Then run `add <the loop file> --kind confirm --label "docs round <n>"` before each round. Exit 3 (over budget) means stop. Also stop when two rounds in a row each reopen a fix from the round before. At either stop, give the user each open finding in one line, with the budget rule's four choices. An unattended run stops and reports.
