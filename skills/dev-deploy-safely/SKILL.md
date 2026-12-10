---
name: dev-deploy-safely
description: "Use before production, shared staging, or preview deploys. Verifies environment class, branch freshness, worktree state, tested commits, deploy manifest, smoke checks, and rollback path. Triggers on: dev deploy safely, dev-deploy-safely, deploy safely, deploy-safely, safe deploy, deploy gates, pre-deploy checks, deploy to production safely."
argument-hint: "<service-or-surface> [production|staging|preview] [backend|frontend|infra|cms|container|static|worker]"
---

# Dev Deploy Safely

Use this skill before production, shared staging, or preview deploys.

The core production rule: the branch doing a production deploy must contain every change that is already live or already production-bound.

For shared staging, decide first whether the environment is a production mirror,
QA/demo target, or release-candidate environment. Production mirrors and release
candidates should follow production gates. QA/demo staging can intentionally
diverge, but the deploy record must say what branch/commit is deployed and why
drift is acceptable.

For ephemeral previews, the goal is traceability rather than production parity:
record the branch, commit or artifact, URL, checks run, skipped checks, owner,
and cleanup path.

Fetching tells you what exists remotely. It does not prove your local deploy tree is safe. Deployment tools often publish the files or image from the current worktree, so stale local state can overwrite live fixes from another branch.

## Non-Negotiable Gates

1. Classify the target environment before choosing gates: production, shared staging, or ephemeral preview.
2. Fetch and prune before production or shared staging deploy planning.
3. For production, prove the deploy branch includes the latest remote default branch.
4. For production, check whether local default branch has unpushed production-parity commits.
5. For shared staging, branch freshness and local-default parity are mandatory only when staging mirrors production or is being used as a release candidate. Otherwise record intentional drift.
6. For ephemeral preview, record the branch/commit/artifact and target URL. Default-branch parity is not required unless the preview is used as a release candidate.
7. Audit active worktrees before multi-file or high-risk production/shared-staging deploys.
8. Commit and push the exact tree that passed tests before production deploy. For shared staging, strongly prefer a pushed commit. For preview, at minimum record the local commit or artifact digest.
9. Do not deploy production from a dirty worktree. Staging/preview dirty deploys are allowed only when intentionally testing local changes and the record says so.
10. If another branch has deployed first to the same production or shared staging surface, merge that branch or the live environment diff into the deploy branch, retest, then deploy.
11. Write a deploy manifest for file-based deploys.
12. Pull and diff live files before overwriting production or shared staging files.
13. Back up live files or retain an artifact rollback pointer before replacing production or shared staging.
14. Verify the target environment with smoke checks immediately after deploy.
15. Record what was deployed, how it was verified, which gates were skipped, and how to roll back or clean up.
16. On platforms that split traffic across revisions (Cloud Run, App Engine, Lambda aliases), a production deploy is NOT complete until the new revision serves **100% of live traffic** and you have smoked the **live production URL**. A revision deployed with no traffic and never flipped is **deployed dark**, not a finished deploy - see "Definition of done" below.
17. Before merging any change you classify as non-deploy (docs, skills, config), prove the merge does not deploy. See "Does merging this deploy?" below. If it does deploy, it IS a production deploy: run these gates or get explicit approval.

## Definition of done: live means 100% traffic, not just a new revision

"Deploy to production" and "put it straight to live" mean one thing: **the new revision serves 100% of production traffic on the real production URL, and you verified it there.** They do NOT mean "a new revision exists in production."

On traffic-split platforms the safe recipe deploys the new revision with **no traffic** first (a dormant revision), verifies it, then **flips traffic to it**. That flip is the step that makes the change live. Skip it - or stop after a green check on the revision's own tag/preview URL - and the new revision sits at **0% traffic** while the live URL keeps serving the old code. That is "deployed dark": present in production, serving nobody.

- Leaving a revision at 0% traffic is valid ONLY when a staged, canary, or dark rollout was explicitly requested. Then say so, record it, and hand over the single traffic flip that is still owed.
- Absent that request, flipping to 100% and smoking the live URL is mandatory before you call the deploy done.

> **Word of caution on "dark".** Teams often also use "dark" for a feature shipped behind an OFF flag (code live at 100% traffic, feature switched off). That is a different thing from a 0%-traffic revision. Both are "not actually live"; say which one you mean.

**Re-read live state right before the flip.** Another session can deploy the same service between your gates and your flip. At gate time, record the revision at 100% traffic and the image of every job that runs the same image. In the same script as the flip, read them again and abort if any differs. Never flip that revision after a mismatch: find who moved it (revision list or audit log); a rollback or a job that moved on its own means stop and ask its owner; otherwise gate 10 applies (build again from a branch that contains what now serves, deploy a new revision, run every gate again). Delete the abandoned 0% revision, or record it as superseded and not to be flipped.

**After a clobber, recover forward.** The victim's work is safe in their branch or commit. Recover by merging their branch (or main) and redeploying the superset. Do not panic-rollback, because that clobbers the other direction.

**Run the FULL deploy gate on every deploy.** That includes the 2nd and 3rd small follow-up in a session. A follow-up deploy that only eyeballs git is how a clobber happens. Container build logs show no warning about commits missing from a source-archive deploy, so catch the clobber before the deploy.

**The deploy's own record is part of "done", in the same run.** A doc that only records or reflects the deploy you just shipped and verified (writing the deploy record, flipping a deploy-log entry from PENDING to LIVE, an OWED-to-DONE QA line) is completed in the SAME run as the deploy, not left as a follow-up. It never covers new code or any other change.

## A permission wall is not a stop signal

On a headless or shared machine the ambient cloud identity is often narrow on purpose, so a gate read (build history, revision describe, image digest, logs) can fail with 403 / `PERMISSION_DENIED`, or return an empty list. Before you mark a gate as blocked, hand off, or ask the owner to log in with a personal account:

1. Check whether your environment provides an elevated, read-capable impersonation identity (your machine runbook or environment names it). Use only the identity it names. Never look up or guess other service accounts you might be able to impersonate. If there is none, the normal hand-off applies.
2. If there is one, re-run the read as that identity: `--impersonate-service-account=<sa>` on gcloud, or the `CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT=<sa>` prefix, which also covers `gcloud storage` and bq. Python Google clients ignore both: build impersonated credentials in-process (`google.auth.impersonated_credentials`). Confirm the re-run printed the impersonation warning (or otherwise ran as the elevated identity); if it did not, the tool ignored the setting.
3. An empty result from the narrow identity is not proof that nothing exists. Re-run it impersonated before you trust it.
4. **A stale user login file can break the in-process swap.** On a VM or container host, an ADC file (`~/.config/gcloud/application_default_credentials.json`) is used before the metadata identity. A dead `authorized_user` login there makes impersonation fail with "Reauthentication is needed". Check the file's `type` (`jq -r .type <file>`). If it is a dead `authorized_user`, rename it aside (for example `.stale-<date>`), never delete it, and confirm the default credentials now return the machine identity. A per-command workaround: point `CLOUDSDK_CONFIG` at an empty private directory.
5. Impersonation gives capability, not approval. Every gate in this skill still applies, and so does your confirm-first list (authz, secrets, data, migrations, anything irreversible, external comms). Never log in with a personal account on a headless box: it cannot reauthenticate unattended, and it can poison a shared config.

## Does merging this deploy?

A merge to a default branch can deploy production even when the repo shows nothing: cloud build push triggers live in the cloud project, not in `.github/`. A docs-only merge can redeploy production this way. Check all three before calling a merge non-deploy:

1. **Repo:** CI workflow push triggers, their `paths` / `paths-ignore`, and any change-detection job that decides which deploy legs run.
2. **Git host evidence (no cloud access needed):** the check runs from your cloud build app on recent default-branch commits (for GitHub: `gh api repos/<owner>/<repo>/commits/<sha>/check-runs`). `success` with "Build <id> successful" means that push built. `neutral` with "Changed files did not match file filter" means a trigger filter skipped it. No build run at all means no connected trigger fired. Check a commit you know shipped first, as the positive control.
3. **Authoritative:** in the target project, list the build triggers (read `includedFiles` / `ignoredFiles`) and the builds for the commit (`gcloud builds triggers list` and `gcloud builds list --filter="substitutions.COMMIT_SHA=<sha>"`). This needs build read access; use an admin identity if yours lacks it. **List triggers once per region.** Without a region flag the command lists only global triggers and returns an empty list, with no error, for regional ones. Cover `global` and every region the project deploys in, and run the same command on a project you know has triggers as the positive control before you trust an empty result. (A repo that deploys solely via GitHub Actions usually has no cloud triggers.)

**After the merge, prove it by the merge commit, not by time or by the latest run.** For a GitHub Actions deploy, read the run for that commit (`gh run list --repo <owner>/<repo> --workflow <deploy workflow> --commit <merge sha>`) and its jobs: the latest run can belong to another merge that landed after yours. Run the same line first on a merge you know deployed, as the positive control, and trust an empty list only after the control shows a run. For Cloud Build, use the `COMMIT_SHA` filter in check 3, not a `createTime` window: a window that starts after the merge shows no build and proves nothing.

**Also read the check run of any app that reacts to every push** (for example a serverless/worker deploy GitHub app). Its check run on a commit says whether that push deployed. Prove a skip from a past default-branch commit that changed the same files as your PR (`gh api 'repos/<owner>/<repo>/commits?path=<file>'`, then that commit's check runs): a docs-only commit proves nothing for a script change. Use a commit that touched the app's own folder as the positive control; if that commit predates the app and shows no check run, say in the record that the control is missing.

**A merge to a skill or config repo that feeds an unattended live agent also deploys.** If an agent refreshes its installed plugin or config automatically and uses it to send customer messages or move money, treat merges touching those skills or triggers as deploys under rule 17.

**A disabled Cloud Build trigger stops only its automatic runs.** `gcloud builds triggers run <trigger>` still builds it and, if the build file deploys, ships production. So "disabled" is not "cannot deploy". To find who ran one, read the Cloud Build audit log for `RunBuildTrigger`.

To stop docs-only merges deploying, add `ignoredFiles` to the trigger, but only for paths the image never contains: check the Dockerfile `COPY` list first (some images copy a docs subfolder). Change the trigger once (describe, edit, `gcloud builds triggers import`); the describe output is the rollback.

**A docs-only merge can ship another session's code.** A deploy workflow cancels a superseded run, and each run ships everything since the last successful deploy. If another session's code merge had its run cancelled and nothing later succeeded, your docs-only merge ships that code. Before a docs merge to an auto-deploy branch:

- List recent runs on the default branch: `gh run list --repo <owner>/<repo> --workflow <deploy workflow> --branch <default> --limit 5`.
- Wait for an in-progress run to finish, so you do not cancel it.
- If a recent code merge shows `cancelled` with no later success, your merge will ship it: say so in the report, or wait for its owner.
- After the merge, read the run's jobs for your merge commit and report which legs ran.
- Use a merge-queue / clear-to-merge helper where the repo provides one.

Repo tiers and the required-check gate: [references/github-deploy-gate-standard.md](references/github-deploy-gate-standard.md).

## PR merge gate: gate, auto-recover, merge

When a deploy or integration lands through a PR (for example a merge to a `main` that auto-deploys), gate the merge on the check results of the PR's head commit, and merge only that commit. Two scripts bundled with this skill do the gating. `<DEPLOY_SKILL_DIR>` below is this skill's "Base directory for this skill", pasted literally; the scripts need `gh` and `python3`.

- `<DEPLOY_SKILL_DIR>/scripts/pr-checks-green.sh` waits for the PR's checks and prints the head SHA (the only stdout line) only when it is safe to merge that commit. Exit codes: 0 green, 1 red, 2 no checks registered, 3 checks still running at the time limit, 4 usage error, `gh` error, merge conflict, behind, or missing Python, 5 GitHub could not be reached (a `STOP: NETWORK` line: the checks were not read, so this is not a red check; run it again).
- `<DEPLOY_SKILL_DIR>/scripts/gate-merge.sh` runs that gate, updates a behind branch (a merge, never a force-push) and gates again up to 3 times, refuses to merge onto a red base branch, merges only the gated commit with `--match-head-commit` (retrying transient GitHub errors and optionally falling back to a SHA-pinned REST merge when `--admin` is passed), and confirms the PR state is `MERGED`. When a PR has no checks and the Codex PR bot (`chatgpt-codex-connector[bot]`) has commented on it, `gate-merge.sh` runs `<DEPLOY_SKILL_DIR>/scripts/codex-pr-review-wait.sh` for the gated head first and stops if there are findings or no completed review. Set `GATE_MERGE_EXPECT_HEAD=<full 40-character sha>` when a caller proved one head (for example a check that the merge deploys nothing): a push after that proof then stops the merge instead of merging the new head. When it reads the base branch for the red-base check, it leaves out a failed Dependabot updater run (a crashed dependency update is not CI); every other failure on the base still counts.

What "green" means to the gate: every check on the head commit finished with SUCCESS (SKIPPED, CANCELLED and every other result is red); an optional check that came back NEUTRAL (a bot that declined to run) and is not a required check of the base branch counts as passed, while a required NEUTRAL check stays red; every check the base branch requires is present (a job that waits on another job registers its check late, so a list that looks green too early is possible: the gate sees the same head commit green on two polls in a row); every GitHub Actions run for the head commit is complete; the PR has no merge conflict and is not behind a base that requires up-to-date branches.

Run the gate and the merge as ONE background Bash call (the gate waits up to 30 minutes, and `SHA` does not survive into a later call):

```bash
SHA=$(bash "<DEPLOY_SKILL_DIR>/scripts/pr-checks-green.sh" --repo <owner>/<repo> <pr>) \
  && gh pr merge <pr> --repo <owner>/<repo> --squash --match-head-commit "${SHA:?gate did not pass}"
```

or, in the same way, `bash "<DEPLOY_SKILL_DIR>/scripts/gate-merge.sh" <pr> --repo <owner>/<repo>`, which prints `MERGED <pr>` or `STOP: <why>`.

**In a harness that refuses a `$(...)` plus `bash <script>` line** (for example a worktree-bound agent session), split the one-call form into two calls:

1. Run the gate in the background, by the script's literal absolute path (no `bash` in front, no variables), with output to files: `<DEPLOY_SKILL_DIR>/scripts/pr-checks-green.sh --repo <owner>/<repo> <pr> > <scratch>/gate.txt 2> <scratch>/gate.err`
2. When it exits 0, read the head SHA from the first line of `gate.txt` and the `GREEN:` line from `gate.err`, then merge that exact commit: `gh pr merge <pr> --repo <owner>/<repo> --squash --match-head-commit <sha from gate.txt>`.

`--match-head-commit` still refuses the merge if a push moved the head after the gate. Never gate on `gh pr checks --watch`: it can exit 0 on a CANCELLED check, and started right after a push it can finish on the PREVIOUS head's checks.

**In cloud/restricted sessions where GitHub GraphQL is blocked (HTTP 403),** `pr-checks-green.sh` and `gate-merge.sh` stop with exit 4 at `gh pr view`, and `codex-pr-review-wait.sh` cannot read PR state. That is not a red gate. Gate over REST with the same rules, on two polls in a row for the same head:
- every check run in `gh api --paginate 'repos/<owner>/<repo>/commits/<sha>/check-runs?per_page=100'` is completed and `success` (a NEUTRAL run passes only when it is not required; SKIPPED, CANCELLED, and every other result is red);
- every required check is present: read the names from `repos/<owner>/<repo>/rules/branches/<base>` and `branches/<base>`, and read `commits/<sha>/status` when a required check is a commit status;
- every run in `gh api --paginate 'repos/<owner>/<repo>/actions/runs?head_sha=<sha>&per_page=100'` is completed with conclusion `success`, `skipped`, or `neutral`;
- any review-bot wait still applies (poll issue comments for the bot's completion marker on that SHA, 15-minute limit with independent-review fallback, then read `pulls/<pr>/comments`).
Then check `pulls/<pr>` still shows that head and `mergeable_state` is `clean` (or `unstable` only from a non-required NEUTRAL check), and merge over REST/GitHub MCP pinned to the full SHA (`expectedHeadSha`).

`gh pr merge --match-head-commit` needs the full 40-character sha: the gated sha from the gate output, or the output of a separate `git rev-parse HEAD` call run in the PR's branch checkout (it must equal the gated sha). A short sha is rejected, and a sha typed from memory can fail as "Head branch was modified".

**Read the PR's inline review comments before every merge, even when branch protection does not require it.** The green gate sees checks only. An automated PR review bot (such as `chatgpt-codex-connector`) posts its findings as inline review comments, and it can post a blocking finding after CI is green. Where a bot reviews your PRs, wait for it to finish using `<DEPLOY_SKILL_DIR>/scripts/codex-pr-review-wait.sh <pr> --repo <owner>/<repo> --sha <full 40-character gated sha>` (or poll for its completed review on the head commit for up to 15 minutes), then read `gh api --paginate repos/<owner>/<repo>/pulls/<pr>/comments` and the PR reviews before `gh pr merge`. Do this again after each push that changes the PR's own files, because a push starts a new review (with the wait script posting `@codex review` once if needed unless `--no-request` is passed). In such a repo, do not use the one-call forms above (except `gate-merge.sh` on a no-checks PR where the bot has already commented): use the split form (gate alone, then wait for and triage the bot's review of the gated commit, then merge with `--match-head-commit`). If the review does not complete in 15 minutes, do not merge on it: run an independent review (`review-with-codex`) of the gated commit and merge only when it has no critical or high finding, or ask the owner. Fix a critical or high finding before the merge; reply on the thread for any finding you decline.

**A `STOP` that says "API rate limit exceeded" (HTTP 403) is not a failed gate.** Check `gh api rate_limit --jq .resources.core` (its `reset` is a Unix timestamp), wait until the reset, then run the gate again. Never merge on a gate that did not finish.

**A repo with no CI** (no workflows, no required checks) shows 0 checks on every PR. Without `--allow-none` the gate waits its full 30 minutes, then stops with exit 2, "no checks registered". Add `--allow-none` to the gate line there. It is safe on any repo: the script passes a PR with no checks only after a short grace period, and only when the repo has no workflows and no required checks; anywhere else it still waits for real checks. (A PR with no checks also passes by itself when the base branch demonstrably requires none and the merge state is clean.)

The gate is stricter than the watch, so a non-green result is NOT a stop by itself. Recover ONCE, then gate again:

- **A CANCELLED check, or a known infra flake** (for example a docker build failing on a package-index read timeout): `gh run rerun <run-id> --failed`, then gate again.
- **A repo's own check fails with "unexpected end of JSON input"**: a GitHub API read failed inside the check script. Run `gh run rerun <run-id> --failed`, then gate again. If it fails the same way twice, treat it as real and read the log.
- **A required check shows IN_PROGRESS but its conclusion already reads SUCCESS** (a stuck check run): the gate waits until it times out. Re-run only that job: `gh run rerun --job <job-id>` (the job id is the last number in the check URL `.../runs/<run-id>/job/<job-id>`), then gate again.
- **`BEHIND`:** merge the base branch into the PR branch (`gh pr update-branch <pr> --repo <owner>/<repo>`), wait until `mergeStateStatus` is no longer `BEHIND` or `UNKNOWN`, then gate again once. The head SHA changed, so decide whether the new head needs a new bot review: it does not when the PR's net change is identical (`git fetch origin`, find each head's merge base with `git merge-base origin/<base> <head>`, and compare `git diff --binary <merge base> <head> | git patch-id --verbatim` - never `--stable`). Equal IDs mean the review still holds (record both SHAs); different IDs or an unverified check mean re-request the review and wait again. On repos without the bot, `gate-merge.sh` updates behind branches automatically (up to 3 times); with `GATE_MERGE_EXPECT_HEAD` set, an update stops unmerged by design.
- **The head moved** (`--match-head-commit` refused, or a new push landed): gate again on the new head.
- **Only SKIPPED checks are not SUCCESS, and none of them is a required check of the base branch:** treat it as green and merge with the head SHA (`gh pr view <pr> --json headRefOid --jq .headRefOid`).
- **An optional NEUTRAL check** (for example "review declined" or "Code review skipped" when review spend is capped): the gate already counts a NEUTRAL check that is not a required check of the base branch as passed, prints any optional Claude review details on stderr, and reminds you to confirm an independent review covered the commit. A required check that comes back NEUTRAL stays red.

Stop only when a check still fails after that one recovery pass (a genuine failing test or build). That is a broken change, so report it with the failing job's log excerpt; do not merge around it. Unresolved review threads are the next section.

`gate-merge.sh` also takes `--admin` (self-merge as a ruleset bypass actor; use it only on your own non-deploy PR, and never as the first answer to a BLOCKED merge: see the next section), `--delete-branch` (not from inside a worktree of that repo) and `--allow-red-base` (merge although the base branch is red, only for the PR that fixes it).

## Merge refused as BLOCKED with green CI

When `gh pr merge` refuses and `gh pr view <n> --json mergeStateStatus` prints `BLOCKED` while every required check is green and no approval is required, do this before you reach for an admin override:

1. **Check your repo's own notes first** (a gotchas or runbook doc): another session may already have solved it.
2. **Check for unresolved review threads.** A branch ruleset with `required_review_thread_resolution: true` blocks the merge while any review thread is open, and GitHub's error does not say so. Review bots post inline review comments on PRs, so this recurs:
   ```bash
   gh api repos/<owner>/<repo>/rules/branches/<base> --jq '.[] | select(.type=="pull_request") | .parameters.required_review_thread_resolution'
   gh api graphql -f query='query{repository(owner:"<owner>",name:"<repo>"){pullRequest(number:<n>){reviewThreads(first:20){nodes{id isResolved comments(first:1){nodes{author{login} body}}}}}}}'
   ```
3. **Treat each thread as review input:** fix a valid point (push the fix and let CI re-run), or answer it. Then resolve it:
   ```bash
   gh api graphql -f query='mutation{resolveReviewThread(input:{threadId:"<thread id>"}){thread{isResolved}}}'
   ```
4. **No open threads? Read the rulesets.** `gh api repos/<owner>/<repo>/rules/branches/<base>` lists every active rule. A rule such as `update` (who may update the branch) or a pull-request rule with extra approval settings can block a green PR. Read the ruleset (`gh api repos/<owner>/<repo>/rulesets/<id>`): its name, creation date, and `bypass_actors`. GitHub applies an admin bypass only when the merge asks for it (`gh pr merge --admin`), and that flag skips every rule, so report the ruleset and use `--admin` only on the owner's explicit word.
5. **Merge normally**, without an admin override. Re-check the threads after each push, because the bot can review the new commit.

`BEHIND` is a different state: merge the base branch into the PR branch, push, and wait for the checks to re-run.

## Serving revision built from a branch that was later squash-merged

On revision-based platforms (Cloud Run), a revision's `git-sha` label is the commit of the branch it was **built** from. If that branch's PR is later **squash-merged**, `main` holds the same content under a new sha. The serving sha is then never an ancestor of `main`, so the anti-clobber check `git merge-base --is-ancestor <serving-sha> HEAD` fails on every later deploy, even when nothing live is missing.

Do not stub or skip the check. Prove containment **by content**, inside the same `set -e` block as the traffic flip:

1. Fetch the commit: a short sha cannot be fetched by itself, so run `git fetch origin refs/pull/<n>/head`.
2. Pin the exact serving revision and its sha. Abort if either changed since you checked.
3. Confirm the squash commit is an ancestor of HEAD.
4. Diff every **build input** (take the list from the Dockerfile `COPY` lines) between the serving sha and HEAD: `git diff --quiet <serving-sha> HEAD -- Dockerfile <manifests> src ':(exclude)<your changed files>'`. It must be empty apart from this change's own files.
5. Say in the deploy record that the content check replaced the ancestor check, and why.

**Prevention:** when a PR's revision is already serving (you deployed from the branch, then merge), merge that PR with a **merge commit** (`gh pr merge --merge`), not a squash. The serving sha then stays an ancestor of `main`, and the next deploy's ancestor check passes on its own. Repos whose CI builds from `main` after the merge do not hit this.

## Production serves a branch that was never merged

The ancestor check also fails when the serving revision was built from a branch that never reached `main` (no PR, or an open one). That is not a false alarm: a build from `main` would remove that branch's work from production.

1. **Rule out the squash case first.** Search the PRs by the full sha from the revision's label: `gh pr list --repo <owner>/<repo> --state all --search <serving-sha>` (it finds a PR by any of its commits, also after its branch was deleted; a sha shorter than 7 characters finds nothing). If a merged PR holds the sha, follow the squash section above instead. Otherwise, after `git fetch origin`, `git branch -a --contains <serving-sha>` names the branch; if only a closed PR holds the sha, fetch it with `git fetch origin refs/pull/<n>/head`. List its unmerged work with `git log --oneline origin/main..<serving-sha>`. If no branch and no PR holds the sha, stop and report it: the serving tree may not be rebuildable from git.
2. **Stop and ask the owner.** Which tree ships is a product decision: keep the live feature (recommended), or drop it.
3. **To keep it:** branch from the serving sha, never the branch tip. Code on the tip beyond the serving sha is not live: leave it on its branch and tell the owner. Then `git merge origin/main`, and also merge your own change's branch if it is not on `main` yet; on a conflict, `git merge --abort` and stop for the owner. Check that the build inputs differ from the serving sha only by your change and `main`'s own updates (`git diff --stat <serving-sha> HEAD -- <Dockerfile COPY paths>`). If they differ by anything else, stop and show the extra files to the owner before step 4. The serving sha is now an ancestor of HEAD and HEAD is not behind `main`, so every gate passes unchanged.
4. Review that deploy delta and open a PR of the branch to `main`. If a merge to `main` deploys this service through CI, merge the PR first (step 5) and let CI ship it, instead of deploying from the branch. Otherwise deploy the branch with every gate, then merge. If the branch already had an open PR, use that one, or close it when the new one merges.
5. **When you deployed from the branch** (step 4's second case), merge that PR with a **merge commit** (Prevention, above), so later deploys from `main` keep the live work and pass the ancestor check on their own. When CI ships from `main`, the normal squash merge is fine: the serving sha is then `main`'s own commit. The one-call `gate-merge.sh` always squashes, so use the split form of the PR merge gate above (with its review wait where the repo has a bot), and `--merge` in place of `--squash`. If the repo's ruleset allows only squash merges, squash, and write in the deploy record that the next deploy needs the content proof in the squash section above.

## Serving revision with no `git-sha` label

A revision deployed by hand before the label rule has no `git-sha`, so the ancestor check has nothing to test. Do not stub it. Prove containment **by content**:

1. **Export the serving image's app files.** `crane export` applies the layers in order for you; by hand, apply them in manifest order, and treat `.wh.<name>` as "delete `<name>`" and `.wh..wh..opq` as "empty this folder". **Abort the proof** if the export fails (a 403 under a narrow identity: follow the identity rule above first), is empty, or lacks the file the Dockerfile `CMD`/`ENTRYPOINT` runs. Write the exported file count for the `COPY` paths in the deploy record. Name each file a Dockerfile `RUN` step generates under those paths (build output, codegen): `main` does not hold it, so once you check that the `RUN` line makes it, leave it out of step 2's match and stop, and list it in the deploy record.
2. **Find the `main` commit that holds every exported file.** For each text file, strip carriage returns (an image built from a Windows checkout has CRLF in every line; leave binary files as they are), run `git hash-object` on it, and run `git log --first-parent origin/main --format=%H --find-object=<hash>`. That lists commits that add *or* remove the blob, so confirm each candidate with `git rev-parse <commit>:<path>` (`<path>` is the repo path the Dockerfile `COPY` maps the image path from; it must print the same hash): the newest commit whose tree holds every file is the **proven commit**; when every file equals `origin/main`, that is `origin/main`. Then compare the other way: a file under the `COPY` paths in the proven commit but missing from the export is a deletion, a `.dockerignore` entry, or a file added after the image was built (then try the next older candidate); with none of these, stop. **Any file that matches no commit on `main` is live work `main` lacks, and so is a set of files no single commit holds together (a mix of two builds):** stop and follow "Production serves a branch that was never merged" above, step 2. When the image holds only build output (a `dist/` folder), anchor on the exported `package.json` and lockfile instead, then rebuild the proven commit in a scratch copy (the Dockerfile's base-image version and its `ARG`/`ENV` values) and compare; if the output still differs, treat it as not proven and stop for the owner.
3. **Positive control:** the lookup in step 2 must hit for one exported file you know is in `main`. If it hits nothing, the export or the CR strip is broken, not proven.
4. In the flip's `set -e` block, abort unless the serving revision name and image digest still equal the ones you proved, and the proven commit is an ancestor of HEAD.
5. Say in the deploy record that the content proof replaced the ancestor check, the proven commit, and why. Use the proven commit as the serving commit in step 1 of "Name every commit a traffic flip ships", which has no build record to read.

## Name every commit a traffic flip ships

The ancestor check and the content proof guard against losing live work. Neither lists what else the flip adds. Before a traffic flip:

1. Find the commit each image was built from: the image of the revision now at 100% traffic, and the new revision's image. Take each from the build record of that image's digest. Do not trust a registry tag (it can move) or a revision label alone (labels are set at deploy time, and a redeploy can reuse an old image).
2. Fetch both commits (a squash-merged branch commit may need `git fetch origin refs/pull/<n>/head`), then read `git log --oneline <serving>..<new>` and `git diff --stat <serving> <new>`. When the serving commit was squash-merged, the log also lists the squash commit on `main`, which is already live: it only adds to what you check.
3. Name each commit in the deploy record (Step 10).
4. Stop and ask the owner before the flip when the list holds a change that is not reviewed or not yours to ship, or when you cannot tie an image to a commit.

This matters most where a merge to `main` builds a revision with no traffic and a person promotes it later: the serving revision can be weeks behind `main`.

## Environment Classes

| Environment | Use case | Required posture |
|---|---|---|
| Production | Customer-facing app, live API, live CMS/plugin files, production infrastructure | All gates mandatory |
| Shared staging | Long-lived staging, QA, demo, or release-candidate environment used by multiple people | Fetch, test, manifest, active-worktree awareness, smoke checks, and rollback pointer required; default-branch parity depends on whether staging mirrors production |
| Ephemeral preview | Short-lived branch preview or local validation target | Record branch/commit/artifact, URL, checks run, skipped checks, owner, and cleanup path |

Treat staging as production for any surface that uses production data,
production credentials, customer-visible URLs, shared live files, or shared
mutable infrastructure.

## First deploy of a new Cloud Run service

When the service does not exist yet, read [`references/first-deploy-cloud-run.md`](references/first-deploy-cloud-run.md). It covers the deny-test, the one bootstrap deploy on the owner's go using the CI-built digest, and the PR that proves the gated path. A first deploy sets auth and secrets, so it stays confirm-first. A setup script is never the redeploy recipe.

## Cloud Functions gen2 (source-only deploys)

A gen2 function deploys from source: `gcloud functions deploy <fn> --gen2 --source=<dir>`. A digest deploy does not apply. The integrity proof is the served source. Run Steps 1-4 first. Then run these gates.

**Before the deploy**

1. Capture the live config: `gcloud functions describe <fn> --gen2 --region=<r> --format=json`. Save the file.
2. Download the live source zip (the bucket and object are in `buildConfig.source.storageSource`). Check that the function's files in the zip are byte-identical to `origin/<default>`. If they differ, someone shipped something that is not on the default branch. Stop.
3. Deploy from the pushed, tested tree. Pin `--service-account` to the live runtime service account. Never pass `--set-env-vars` or `--set-secrets`: they replace the live config.

**After the deploy**

1. Download the served zip again. Check that it is byte-identical to the deployed commit and contains the change marker.
2. Diff the describe JSON from before and after. Only the build, the source generation, the revision and `updateTime` may change.
3. Run the function once. For a scheduler-triggered function, run `gcloud scheduler jobs run <job>`. Read its result line from the logs. It may be in `jsonPayload`, not `textPayload`.

A gen2 deploy serves 100% on the new revision at once. There is no dark step to flip.

**Rollback:** check out the previous source and run the same deploy command.

## Step 1: Branch Freshness Gate

Run from the deploy worktree:

```bash
git fetch origin --prune
git status --short
git branch --show-current

DEFAULT_BRANCH=$(git symbolic-ref refs/remotes/origin/HEAD 2>/dev/null | sed 's|^refs/remotes/||')
[ -z "$DEFAULT_BRANCH" ] && DEFAULT_BRANCH="origin/main"

git rev-list --left-right --count "$DEFAULT_BRANCH"...HEAD
git log --oneline --decorate -10
```

Interpretation:

- The first number from `rev-list` is commits behind the remote default branch.
- Behind must be `0` before production deployment.
- If deploying from the default branch, run `git pull --ff-only`.
- If deploying from a feature branch, merge or rebase the remote default branch into the feature branch and rerun tests.
- If the branch is ahead, those commits are part of the deploy. Confirm that is intended.
- For shared staging, enforce `behind = 0` only when staging mirrors production or is being used as a release candidate. Otherwise record the intentional drift and reason.
- For ephemeral preview, `behind > 0` can be acceptable. Record the branch base so reviewers know what is and is not included.

Any branch update invalidates earlier test and deploy checks. Rerun them.

**`main` gains a commit between the build and the traffic flip.** Merge it, push the merge, then check `git diff --quiet <built sha> HEAD -- <build inputs>`: the Dockerfile itself, every path its `COPY` lines name, the manifests and lockfile, `.dockerignore`, `.gcloudignore` (when the build uploads with `gcloud builds submit`), and the build config. When the diff is empty (for example a docs-only commit the image never copies), the built image is still exact: re-run the tests on the merged head, keep all three ancestor checks (the serving sha is an ancestor of the built sha, the built sha is an ancestor of the pushed HEAD, HEAD is not behind `main`), flip without a rebuild, and record the empty diff in the deploy record. Any difference means a rebuild.

## Step 2: Local Default Branch Parity Gate

This catches a common failure mode: local default branch contains production fixes that have not been pushed, while the deploy branch has merged only `origin/main`.

Run:

```bash
git rev-list --left-right --count "$DEFAULT_BRANCH"...main
git log --oneline --decorate "$DEFAULT_BRANCH"..main
git merge-base --is-ancestor main HEAD && echo "deploy branch contains local main" || echo "DEPLOY BRANCH MISSING LOCAL MAIN"
```

Interpretation:

- If local `main` is not ahead of `origin/main`, continue.
- If local `main` is ahead and you are deploying from `main`, push `main` before deploying unless an approved local-only deploy process exists.
- If local `main` is ahead and you are deploying from another branch, the deploy branch must include those local commits or those commits must be pushed and merged.
- If local `main` has unrelated work, stop and split, push, merge, or defer before deploying.

Adapt `main` to your repository's default branch name when needed.

This gate is mandatory for production. For shared staging, run it when staging is
meant to mirror production or when staging can overwrite shared/live files. For
ephemeral preview, record local-main divergence only if the preview is being used
as a release candidate.

## Step 3: Active Worktree Gate

Before a production or shared-staging deploy that can overwrite multiple files or shared infrastructure, list active worktrees:

```bash
git worktree list --porcelain
for wt in $(git worktree list --porcelain | awk '/^worktree / {print $(2)}'); do
  echo "== $wt =="
  git -C "$wt" status --short --branch
  git -C "$wt" log --oneline --decorate "$DEFAULT_BRANCH"..HEAD --max-count=12 || true
done
```

Your tooling may refuse `git -C <other-worktree>`, heredocs, or `$(...)` around git (some agent harnesses bind a session to one worktree). Audit the other worktrees through refs instead, from your own worktree, one plain command per call (or split into plain commands):

```bash
git worktree list
git log --oneline origin/main..<other-branch>      # what the other worktree has that main lacks
git diff --stat origin/main...<other-branch>       # which files it touches
```

This sees committed work only; an uncommitted change in another worktree is invisible here, so ask its owner if the deploy surface overlaps.

Stop and reconcile if:

- Another worktree is dirty and touches deploy files.
- Another worktree is ahead and has already deployed.
- Another branch contains production-bound or shared-staging-bound changes that are not in this deploy branch.
- A teammate is actively working on the same deployment surface.

For isolated preview environments with separate URLs and no shared file targets,
this gate is optional. Still record the preview branch and target URL.

## Step 4: Test The Exact Tree

Run the project's normal checks before deploy.

Examples:

```bash
npm test
npm run lint
pytest -q
ruff check .
terraform plan
```

Then verify:

```bash
git diff --check
git status --short
```

A raw wip (or placeholder) commit inside the deploy range blocks a MANUAL build-from-working-tree deploy, because it can ship straight into the built artifact. It does NOT block a pipeline that squash-merges the PR to the default branch (for example `gh pr merge --squash`): the squash collapses every branch commit, wip included, into one commit before the image is built, so the wip never reaches the deployed artifact. Check which path applies before treating a wip commit as a blocking finding.

If your repo generates docs or fixtures from code (an endpoint manifest, a schema/reference-facts file, an OpenAPI snapshot) and this change alters what they describe, regenerate that artifact before running the full local test suite - otherwise an unrelated-looking drift-check test fails and reads as a mystery break instead of an expected step.

For production build-artifact deploys, record the artifact digest, image tag, package version, or release ID. For production source deploys, commit and push the exact source tree that passed checks:

```bash
git add <changed-files>
git commit -m "Describe production change"
git push -u origin HEAD
```

For shared staging, run the relevant subset of tests for the changed surface and
record skipped production checks. For release-candidate staging, run production
checks. For ephemeral preview, a pushed commit is preferred but not mandatory if
the target is isolated and short-lived; record the exact local commit, artifact
digest, and dirty-file status.

## Step 5: Deploy Manifest

For file-based, static-site, serverless, CMS, or manual upload deploys, write a manifest before uploading.

Include:

| Field | Required detail |
|---|---|
| Local files or artifact | Every file, image, package, or revision being deployed |
| Environment target | Production, shared staging, staging-only, or preview |
| Target | Service name, bucket path, host path, function, worker, route, or preview URL |
| Live baseline | Current environment revision, pulled live copy, or artifact digest |
| Config dependencies | Required secrets, feature flags, environment variables, or constants |
| Target class | Active production, shared staging, staging-only, legacy, archive, mirror, or isolated preview |
| Smoke checks | URLs, commands, logs, metrics, or workflows that prove success |
| Rollback | Backup path, previous revision, image digest, or restore command |

Do not deploy files that are not in the manifest.

## Step 6: Live Pull And Diff For File Deploys

If production or shared staging deploys replace live files, pull the current live target and diff it against local before upload.

Generic pattern:

```bash
STAMP=$(date -u +%Y%m%dT%H%M%SZ)
live_file="/tmp/$(basename "$REMOTE_FILE").live.$STAMP"

# Replace this command with your host, bucket, or provider-specific read.
ssh "$DEPLOY_HOST" "cat '$REMOTE_FILE'" > "$live_file"

diff -u "$live_file" "$LOCAL_FILE" | sed -n '1,200p'
```

Interpretation:

- Only intended feature changes: proceed.
- Live contains another branch's work: merge that branch or patch from live, retest, then deploy.
- Local is missing an emergency hotfix: back-port it locally first.
- The file is legacy or unused: verify the active production route before treating the diff as blocking.
- The live source is unknown: stop and identify it before overwriting.
- The target is isolated preview: live diffing is optional only when the preview does not share files with production or shared staging.

## Step 7: Backup, Upload, Verify

For production or shared-staging file replacement deploys:

1. Back up the live file or ensure the provider keeps restorable revisions.
2. Upload to a temporary path first when the platform allows it.
3. Run syntax checks on the temporary file for interpreted languages.
4. Swap into place.
5. Hash-verify local and remote content.

Example:

```bash
local_hash=$(shasum -a 256 "$LOCAL_FILE" | awk '{print $(1)}')
ssh "$DEPLOY_HOST" "mkdir -p '$BACKUP_DIR' && cp -p '$REMOTE_FILE' '$BACKUP_DIR/$(basename "$REMOTE_FILE").$STAMP'"
ssh "$DEPLOY_HOST" "cat > '$REMOTE_FILE.tmp.$STAMP'" < "$LOCAL_FILE"
ssh "$DEPLOY_HOST" "mv '$REMOTE_FILE.tmp.$STAMP' '$REMOTE_FILE'"
remote_hash=$(ssh "$DEPLOY_HOST" "shasum -a 256 '$REMOTE_FILE' | awk '{print \$(1)}'")
[ "$local_hash" = "$remote_hash" ] || { echo "Hash mismatch"; exit 1; }
```

Set `BACKUP_DIR` to a directory outside the served document root. Never back up next to the live file inside a web root: the copy can be served publicly. Restore with `cp -p '$BACKUP_DIR/<file>.$STAMP' '$REMOTE_FILE'`.

For platform deploys, capture provider output:

- Cloud service revision.
- Container image digest.
- Function version.
- Static hosting deploy ID.
- Database migration version.

## Step 8: Smoke Check

Run checks that prove the changed behavior works in the target environment.

Examples:

```bash
curl -fsS https://example.com/health
curl -fsS https://example.com/api/version
npm run smoke:prod
npm run smoke:staging
provider logs read --freshness=15m
```

Smoke checks should cover:

- Health endpoint or equivalent.
- The route or workflow changed.
- Error logs for the deployed service/environment.
- Metrics or queues if the deploy touches async work.

**Smoke the LIVE production URL, not a revision-tag or preview URL.** On traffic-split platforms you deploy the new revision with no traffic and get a per-revision tag URL. A green check on that tag URL proves the image works; it does NOT prove live traffic serves it. So: flip traffic to the new revision first (for Cloud Run, `gcloud run services update-traffic <svc> --to-revisions=<new>=100`, or the platform equivalent), then smoke the service's real production URL, and confirm the revision now at 100% traffic is the one you built. A tag-URL check that passes while the live URL still serves old code is the classic false pass behind a "deployed dark" outcome (gate 16).

Do not rely on "deploy command exited successfully" as the only verification. A health endpoint returns 200 on the OLD revision too, so `/health` alone never proves your change is live - smoke a route or marker that ONLY the new build serves.

A clobbered SPA passes CLI smoke, because nginx serves `index.html` with 200 for any client route. The running app renders a 404 for the route the clobbering build lacks, so only the browser or persona pass catches it. Confirm the live build by grepping the SERVED bundle for a distinctive feature string (`curl $URL/assets/index-*.js | grep '<copy>'`) and comparing its hash to the local `dist/`.

### Private service: prove a runtime-only capability with a one-off job

- **When:** the service is IAM-only and you cannot mint an invoker token, or the change adds a capability only the runtime identity holds (a delegated mailbox, a cross-project signer, a secret only it can read). A live-URL smoke cannot prove this.
- **What:** before the traffic flip, run the BUILT DIGEST once as a temporary Cloud Run job under the service's runtime service account. Write the pass checks before the run. Then read the job's logs and delete the job, also after a failed run. `--max-retries 0` turns off Cloud Run's task retries, so a transport error cannot start the task again.

  ```bash
  gcloud run jobs create <svc>-selftest --image <repo>@<digest> --service-account <runtime SA> \
    --command <interpreter> --args <entry> --env-vars-file <file> \
    --tasks 1 --max-retries 0 --task-timeout 300s --region <r>
  gcloud run jobs execute <svc>-selftest --wait --region <r>
  # read the logs, then delete the job (also after a failed run)
  gcloud run jobs delete <svc>-selftest --region <r> --quiet
  ```

  The env file holds non-secret config only. Never put a secret value in it: give the job a secret by reference (`--set-secrets`) or let the code read it with the runtime identity. If `jobs create` says the job already exists, it is a leftover: delete it and create it again. Never execute a job you did not just create from this digest.

  The job proves the capability, not the traffic. After the flip, still confirm the revision at 100% traffic is the one you built (the check above), and run the live-URL smoke when you can call the URL.
- **Guard:** the job calls the real code path, never a route that reaches customers. A send goes only to an internal address with a TEST marker.

### No page to fetch: prove the image content with a one-off job

- **When:** the change lives in files the service reads at run time (instructions, prompts, config, a removed script), so no served page or bundle shows a marker.
- **What:** before the traffic flip, run a temporary Cloud Run job on the BUILT DIGEST under the service's runtime service account. Its command checks marker strings that only the new build has, and its exit code carries the verdict, for example `--command sh --args=-c,"grep -qF '<new text>' <path> && test ! -e <removed file> && echo CONTENT_OK || { echo CONTENT_FAIL; exit 1; }"`, with `--tasks 1 --max-retries 0 --task-timeout 120s`. Run `gcloud run jobs execute <job> --wait`: exit 0 is a pass. The exit code is the verdict; the marker line is the record. Read it from that execution's logs (filter on the execution name that `execute` prints, and allow a short delay); a failed execution can print no name, so then filter on `resource.labels.job_name` plus `timestamp>="<time noted just before execute>"`, so an earlier run's lines cannot answer; no marker line means not proven, so do not flip. Then delete the job, also after a failed run.
- **Jobs:** use one job per digest (for example `<svc>-gate-new` and `<svc>-gate-old`), and the leftover rule of the subsection above: if `jobs create` says the job exists, delete it and create it again. Never execute a job you did not just create from this digest.
- **Control:** run the same check on the serving digest (`gcloud run revisions describe <serving rev> --format='value(status.imageDigest)'`). Its execution must fail and print `CONTENT_FAIL`. A check that passes on both images proves nothing.
- **`--args` splits on commas.** A comma inside the `sh -c` text breaks the command ("Unterminated quoted string"), which is a fault of the check, not the image. Use marker strings with no comma and no single quote.
- **A marker must sit on one source line.** Long prompt text is often split over adjacent string literals, so `grep -F` misses a phrase that spans two lines. Run `grep -cF '<marker>' <source file>` on the commit first. If the new digest prints `CONTENT_FAIL`, check the marker this way before you suspect the image.
- **A security narrowing (a token scope, a permission) is proven the same way.** The job runs the deployed code path under the runtime service account, with the service's secrets by reference (`--set-secrets`), as a read-only probe (it lists the token's scopes or the identity's permissions; it never tries the narrowed action), and prints only counts and flags, never a value. The serving digest must show the old, wider result.

## Step 9: Cache And Propagation

Do not run broad cache purges as a routine deploy step.

Use targeted purges only when:

- A stale URL is reproduced.
- The changed asset or route is known.
- The purge command and target are recorded.

## Step 10: Deployment Record

Report:

- Branch and commit deployed.
- Every commit the traffic flip shipped, beyond your own ("Name every commit a traffic flip ships").
- Artifact, revision, or file list deployed.
- Environment class and target changed.
- Tests run before deploy.
- Smoke checks and results.
- Any skipped staging/preview gates and why they were acceptable.
- Backups or rollback pointers, in the checked-in record. In the chat report, name them only when a deploy or check failed, the step cannot be undone (data, migrations, deletes, money), or the user asks. If this deploy has no record outside chat (no deployment doc entry, runbook, or PR body), the chat report is the record: name the backup or rollback pointer there.
- Cache purges, if any.
- Any branches or worktrees that still need reconciliation.
- After you remove an IAM or secret grant that older revisions depend on, re-read every rollback line in the record. A rollback to a revision that reads the removed secret starts with no credential, and a `git revert` of the switch does the same. Rewrite each such line to name the path: re-add the grant (an IAM change, so confirm first), then flip or revert; or fix forward. Where you can, remove the grant only after the rollback window has passed.

When the record lives in a checked-in doc (for example a deploy log), write it to that doc in the same run, not only to chat. If a PENDING record line for this deploy is already on the default branch, flip it to LIVE in the same run (a one-line docs PR). Record-only doc work for a deploy that already shipped is inside "done", never a separate follow-up.

Don't `git worktree add` a second worktree just to edit the deployment record on the default branch - it nests inside the current one. Instead switch the current worktree's branch in place: `git checkout -b docs/<slug> origin/main`, edit, commit, push, open the docs PR.

If deploy was blocked, report the exact gate that failed and the safest next action.
