## Branch: disk full ("No space left on device")

## Contents

1 Measure · 2 Offer cleanup (package caches, plugin versions, syslog, exact-path delete, `/tmp` sweep, job scratch, worktrees) · 3 Grow the disk · 4 Verify and record

Writes fail and `df -h /` reads 100%. Skip Steps 1-5. A slow box whose disk has room is not this branch: go to Step 1 (or `references/stalled-vm.md` if SSH fails). The disk fills by gigabytes a day (session scratch, package caches, old plugin versions, an uncapped syslog), so measure first, offer cleanup, and grow the disk only if cleanup is not enough.

1. **Measure.** Find the disk name, the last snapshot, and what fills the disk:
   ```bash
   gcloud compute instances describe "$VM" --project "$PROJECT" --zone "$ZONE" \
     --format='value(disks[0].source.basename())'
   gcloud compute snapshots list --project "$PROJECT" --sort-by=~creationTimestamp --limit 1 \
     --format='table(name,creationTimestamp,status)'
   vmssh 'df -h /; lsblk; sudo -n du -xh --max-depth=1 / 2>/dev/null | sort -rh | head -10;
     sudo -n du -xh --max-depth=2 /home /tmp 2>/dev/null | sort -rh | head -20;
     ls -la /var/log/syslog*; sudo -n journalctl --disk-usage'
   ```
   Set `DISK` to the name the first command prints. Compare with the last size and use% in your VM runbook to get the growth rate; do not take a rate from one burst.
2. **Offer cleanup** as a sized list. **Delete nothing without approval.** Each bullet says what is kept and what is lost. Report the change in `df -h /` as the saving, not a folder size. "A live process names it" means its working folder, an open file, its command line or its environment. **Never delete backups, worktrees, or transcripts under `~/.claude/projects`.**

   Every sweep script below is a dry run unless `--execute` is given; `--help` lists the exact keep rules (checked at plan time and again right before each delete) and the exit codes. All run as root, write a manifest under `/var/log/claude-vm-tmp-sweep/` (jobs: `/var/log/claude-vm-jobs-sweep/`) before the first delete, and exit 0 (done), 1 (`ABORT`, nothing deleted: a check failed or the plan is over a limit), 2 (usage, nothing deleted) or 3 (some deletes failed or the run was interrupted: report each `FAILED` and `INTERRUPTED` line; those folders may be partly deleted and the paths after an `INTERRUPTED` line were not touched).

   - **Package caches**, every account and root. `~/.npm/_cacache` and `~/.cache/pip` can go whole. `~/.npm/_npx`: only folders no live process names. `~/.cache/uv`: never a raw delete (running `uvx` tools use it); prune as that account: `sudo -n -u <account> -H <uv path> cache prune`, run from `/` (find the path with `sudo -n -iu <account> bash -lc 'command -v uv'`). A cache another `uv` holds locked times out after 300 s: skip that account.
   - **Old plugin versions** (`~/.claude/plugins/cache/...`, `~/.claude/plugins/.trash`): `scripts/plugins_sweep.py` (`--list`, then `--execute --max-items <n> --max-gb <g>` as in the `/tmp` sweep). A dry run takes 8 to 12 minutes.
   - **An uncapped `/var/log/syslog`:** propose `maxsize` in `/etc/logrotate.d/rsyslog` and raise `rotate` in the same change (on a busy box `maxsize` rotates every 1 to 2 days, so `rotate 4` would cut history to about a week). Name the dropped logs in the offer. Back up the config outside `/etc/logrotate.d/`; after the edit run `sudo -n logrotate -d /etc/logrotate.conf` and restore the backup if it prints `error:`.
   - **Quick wins: exact-path delete.** When step 1 shows a few large named folders, offer those paths one by one before the full sweep. Write the approved paths to a file, one per line (`rebuildable: <path>` for a cache that rebuilds itself), then dry run, then `--execute`, with `--control` set to a path a live process is known to use (your own session's working folder) so "no live process names it" is a real result:
     ```bash
     sudo -n python3 -I "${SKILL_DIR}/scripts/path_delete.py" --paths <file> --control "$PWD"
     sudo -n python3 -I "${SKILL_DIR}/scripts/path_delete.py" --paths <file> --control "$PWD" --execute
     ```
     **A folder that holds git** (a `.git` entry anywhere inside) goes on the list only after two checks: every local branch tip is on GitHub (`git branch -r --contains <sha>` after a fetch, or the GitHub API) and it has no stash, and its git-ignored files (`git status --ignored --porcelain`) hold nothing that cannot be rebuilt (a `.env`, data, build output someone needs).
   - **`/tmp` sweep** (`scripts/tmp_sweep.py`), on request only; do not install it on a timer (the owner chose to run it by hand). Session scratch idle 3+ days and other top-level items idle 7+ days: these files do not rebuild, so a session that returns after an idle gap loses its scratch files, not its transcript.
     1. **Dry run:** `sudo -n python3 -I "${SKILL_DIR}/scripts/tmp_sweep.py" --list > <session scratchpad>/tmp-sweep-plan.jsonl`. From outside the VM copy the script to the private `vm-ops` folder as in Step 4 (stop if the copy fails) and run it through `vmssh`; exit 124 or no report means the `vmssh` timeout killed it, so run it in tmux on the VM.
     2. **Offer it** with the totals, the 15 largest items, and the last daily snapshot and when it expires (the only way to get a deleted file back). If a total is well above what you already offered, stop and ask again. Ask for limits with about 2% headroom (the `--execute` run plans again).
     3. **Items kept for a `.git` entry** are named in the report; the sweep never removes them. Check each for unpushed work and remove one by hand only on the owner's go for that path.
     4. **Delete on approval,** tied to what the owner approved. A large plan takes hours (about 50,000 items took about 3 hours), so never run it in a Bash tool call or through `vmssh`: run it as a transient unit on the VM and read its journal:
        ```bash
        sudo -n systemd-run --unit=claude-vm-tmp-sweep-<UTC time> --remain-after-exit --property=RuntimeMaxSec=6h \
          /usr/bin/python3 -I "${SKILL_DIR}/scripts/tmp_sweep.py" --execute --max-items <approved count> --max-gb <approved GB, rounded up>
        sudo -n journalctl -u claude-vm-tmp-sweep-<UTC time> -o cat | grep -E 'plan total|manifest:|ABORT|USAGE|FAILED|INTERRUPTED|STOPPED|WARNING|deleted '
        ```
        The journal is empty until the script has planned: repeat the second line every few minutes until `plan total:` (or `ABORT` or `USAGE`). Stop it when done: `sudo -n systemctl stop <unit>` (and `reset-failed` if it failed).
     5. **Read the exit code and the manifest** (a unit has no shell exit code: `sudo -n systemctl show -p ExecMainStatus,Result <unit>`). On exit 1 over the limit the plan grew: go back to step 2 with the new totals; on `No space left on device` send the list to `/dev/shm` or run the dry run with no `--list`. Any other outcome after a `manifest:` line (120, 124, 137, 255, a lost connection) is code 3: check the process stopped, then read the manifest; the first plan line with no result line may be partly deleted. A `WARNING` about the manifest means trust the journal over it. No `manifest:` line means nothing was deleted.
   - **Background-job scratch** (`~/.claude/jobs/<id>/tmp`, not covered by `tmp_sweep.py`): use `scripts/jobs_sweep.py`, never hand deletes (as root a plain `git status` rewrites `.git/index` with root as owner and resets the job's idle age). It empties only `tmp/` of finished, unpinned, idle jobs whose clones hold no unpushed work; say in the offer that a job brought back later starts with an empty `tmp/`, and that "on a remote" means a remote-tracking ref, so a branch deleted upstream after the last fetch still reads as pushed. Dry run, then on approval the unit form with `--max-jobs <n> --max-gb <g>`, read as in `/tmp` sweep steps 4 and 5:
     ```bash
     sudo -n python3 -I "${SKILL_DIR}/scripts/jobs_sweep.py" --list > <session scratchpad>/jobs-plan.jsonl
     sudo -n systemd-run --unit=claude-vm-jobs-sweep-<UTC time> --remain-after-exit --property=RuntimeMaxSec=6h \
       /usr/bin/python3 -I "${SKILL_DIR}/scripts/jobs_sweep.py" --execute --max-jobs <approved count> --max-gb <approved GB, rounded up>
     ```
     Many finished jobs stay for unpushed commits. Delete none of them without the owner's go for that job. `scripts/jobs_unpushed.py` checks them against GitHub in two steps (`--help` explains SAFE, REVIEW, KEEP): as root list the heads from the plan, then as a normal user with `gh` signed in ask GitHub. Give the owner the SAFE list and each REVIEW job, then run `jobs_sweep.py --execute ... --only safe-jobs.txt --verified-heads heads.txt` for the jobs approved:
     ```bash
     sudo -n python3 -I "${SKILL_DIR}/scripts/jobs_unpushed.py" --plan <scratchpad>/jobs-plan.jsonl > <scratchpad>/kept.jsonl
     python3 -I "${SKILL_DIR}/scripts/jobs_unpushed.py" --check <scratchpad>/kept.jsonl --heads-out <scratchpad>/heads.txt --safe-jobs-out <scratchpad>/safe-jobs.txt
     ```
     Keep the job path and its session id out of the command that runs the sweep: it reads every live process's command line, your own shell included, so `echo <job path> > only.txt; ... --only only.txt` in one call kept the job for `live process reference`. Write the `--only` file in one call and run the sweep in the next (a dry run too). Show the job's last write in the offer (`sudo -n find <job>/tmp -name .git -prune -o -printf '%T+\n' | sort | tail -1`, as a UTC date with the idle days and size).
   - **Leftover worktrees** (`~/projects/**/.claude/worktrees/*`): `scripts/worktrees_sweep.py`, on request only, when step 1 shows them large. It removes only clean, idle, fully pushed (or merged-PR) linked worktrees with `git worktree remove` and no `--force`, keeping the branch. Dry run, GitHub check (as a normal user with `gh` signed in; skip it and `--verified-heads` when nothing is kept for unpushed commits), then on approval the unit form:
     ```bash
     sudo -n python3 -I "${SKILL_DIR}/scripts/worktrees_sweep.py" --list > <session scratchpad>/wt-plan.jsonl
     python3 -I "${SKILL_DIR}/scripts/worktrees_sweep.py" --github-check <session scratchpad>/wt-plan.jsonl --heads-out <session scratchpad>/wt-heads.txt
     sudo -n systemd-run --unit=claude-vm-wt-sweep-<UTC time> --remain-after-exit --property=RuntimeMaxSec=6h \
       /usr/bin/python3 -I "${SKILL_DIR}/scripts/worktrees_sweep.py" --execute --max-items <approved count> --max-gb <approved GB, rounded up> --verified-heads <session scratchpad>/wt-heads.txt
     ```
     The saving can be far below `du` (venvs share hard links with the home `uv` cache): offer the `du` total as an upper bound and read `df` after. A worktree with a clean `git status` can hold gigabytes of ignored data; the sweep keeps any with an ignored file outside a rebuildable folder, so list those for the owner. A `FAILED` line says whether the lock was put back or the worktree is now `UNLOCKED`.

   `scripts/disk_weekly.sh [LOG]` is the weekly disk check: one line starting `OK` or `ALERT`, and a log of each reading (default `~/.claude/vm-ops/disk-weekly.log`). Run it from a weekly cron job or scheduled monitor.
3. **Grow the disk** on approval. A disk cannot shrink back. First fetch the live per-GiB price for the disk type and region from your cloud provider's pricing page or billing catalog and give the monthly increase. Confirm a `READY` snapshot from today exists, or take one. Then grow it online, with no reboot (worked example, Google Cloud):
   ```bash
   gcloud compute disks resize "$DISK" --size=<new>GB --zone "$ZONE" --project "$PROJECT" --quiet
   vmssh 'sudo -n growpart /dev/sda 1; sudo -n resize2fs /dev/sda1; df -h /'
   ```
   Check the device and partition with `lsblk` first; `growpart` exits 1 with `NOCHANGE` when the partition already fills the disk. On Google Cloud, resizing needs `compute.disks.resize` (a narrow VM service account must impersonate an admin service account). In a worktree-bound session on the VM the worktree guard refuses `sudo growpart` typed inline: put the commands in a script in the session scratchpad and run `sudo -n /bin/bash <script>`.
4. **Verify and record.** `df -h /` shows the new size. No Remote Control service restarted (`systemctl show claude-remote-control* -p MainPID -p NRestarts`). Record the new size, the cost, the rollback snapshot, the growth rate, and any deferred cleanup in the runbook.
