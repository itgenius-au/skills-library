# Branch: VM stalled and SSH failing

Read from `SKILL.md` when the box is starved: SSH logins hang or close, sessions in claude.ai answer slowly or not at all, and Step 1 cannot run. Under high load a box can often recover without a forced reboot.

## Contents

Rules · A metrics, no SSH · B logs, no SSH · C one SSH login gets through · D parked sessions vs spares · E gcloud profile · F user managers after recovery

## Rules for a starved box

- **Look from outside first.** Steps A and B need no SSH, so they add no load.
- **Keep every remote check light:** `/proc` reads and one `ps` snapshot. No `du`, no wide `find`, no `journalctl --since` over hours, no `sudo` call per process. A heavy check on a starved box has turned "slow" into "wedged".
- **One SSH connection at a time, about 5 minutes apart.** Each failed login can leave work on the box. Run retries in the background, with a fixed number of tries.
- **A memory or slowness question is not a disk question.** Read memory and I/O pressure before disk space.
- **Do not stop or start the VM** to clear a stall unless the owner asks: it drops every attached session, and the box can recover on its own.

## Step A: metrics, no SSH

Read Cloud Monitoring for the VM over the last 1 to 3 hours at 5-minute alignment: `compute.googleapis.com/instance/disk/read_bytes_count` (a flat line at one value for many minutes can be the disk's throughput limit; it points to thrash only with high load, memory and I/O pressure, little available memory and many tasks in `D`), `.../instance/memory/balloon/ram_used` (near total RAM: confirm with Step B or `MemAvailable`), and `agent.googleapis.com/processes/rss_usage` (memory per process; needs the Ops Agent; keep only the newest minute of samples, sum by owner and process kind, and say how old the newest sample is).

Call the REST API from a small script that uses the named gcloud profile (Step E). It fetches its token itself (a `gcloud auth print-access-token --configuration=<profile>` subprocess, not google-auth's default credentials) and keeps it in memory: never in a shell variable, an argument or a file. Do not pipe `gcloud auth print-access-token` into `cut` or `echo`: the secret guard blocks it.

## Step B: logs, no SSH

When the Ops Agent ships syslog, Cloud Logging holds the kernel and PID 1 messages (about 15 minutes late during the incident). Filter on the VM's `resource.labels.instance_id` and read: kernel OOM reports (`Out of memory: Killed process`, `invoked oom-killer`, the memory lines; `oom-kill:constraint=... global_oom` means the whole box ran out, not one account's cgroup; the killer often takes small processes with a high `oom_score_adj`, so the real memory users stay); `systemd[1]` `systemd-journald.service: Watchdog timeout` lines (the journal stalling on disk: a symptom, not a cause); and `CRON[...]: (<user>) CMD (...)` lines (how often each job started).

`sshd` messages were not in Cloud Logging in the incident: check whether this VM ships them (search `sshd[` in a calm window); if not, report why a login closed as unknown. A search that finds nothing needs a positive control (any line from the same VM in the same window). The Ops Agent puts syslog text in `jsonPayload.message`, not `textPayload`: search the bare quoted text or `jsonPayload.message:"..."`.

## Step C: when one SSH login gets through

Send one light script over stdin (`--command 'bash -s'` or `'sudo -n python3 -I -'`) that prints an end marker so a cut-off run is obvious. On a starved box this pass can take about 10 minutes and the Bash tool then moves the call to the background, where its `sudo` parts keep running: put a `timeout` on each remote `sudo` command and send the cheap `/proc` reads first, in their own call. Collect in one pass:

- `/proc/loadavg`, `/proc/pressure/{io,memory}`, `MemAvailable`, `Cached`, `SwapFree`, `AnonPages`.
- Process states: the count in `D` and the names most often in `D`.
- Top disk readers: `/proc/<pid>/io` `read_bytes`, two reads about 8 seconds apart (do not trust PID 1's counter).
- The direct children of `cron` processes grouped by command: a pile of the same poller runs without a lock.
- Root processes with PPID 1, more than an hour old, whose arguments start with `find` or `grep` (an orphaned `sudo find` or `grep`; plain PPID 1 matches every system service).

In the same pass run `scripts/memory_burst.py` as root, over stdin: `--command 'sudo -n python3 -I -' < "${SKILL_DIR}/scripts/memory_burst.py"`. It prints `CGROUP`, `ACCOUNT` and `BURST` lines and names no sessions (`--help` explains each line and the exit codes). `limit=none` on a cgroup holding tens of GB is the cause when no Remote Control unit is throttled. A burst points at whatever spawned the sessions: check that account's cron pollers and any resume or session-recovery run before you look at closing sessions. Exit 3 means `burst=UNKNOWN`: never report "no burst" on it; re-run once, then check by hand each item an `UNREADABLE` line names.

## Step D: tell parked sessions from spares

A `claude bg-spare --bg-spare <socket>` process is usually NOT a spare: most are registered parked sessions, and about 100 of them can hold about 30 GB. `scripts/parked_sessions.py` does the three checks read-only (session id and status in `~/.claude/sessions/<pid>.json`, claim socket listening in `/proc/net/unix`, time of the last real message read from the transcript tail, never the file time). Copy it to the private `vm-ops` folder as in SKILL.md Step 4, or in a session on the VM run `sudo -n python3 -I "${SKILL_DIR}/scripts/parked_sessions.py" > <private file>`. It prints one JSON row per process, longest quiet first (`--help` explains `kind`, the `parent` and `session` rows, and exit 3). Names can hold customer names: keep the file private and delete it after. Run it only when the box answers SSH normally.

Never stop these processes in bulk. Step 4's `vm_sessions.py` skips `--bg-spare` processes, so build the owner's list from this script (name, account, quiet time, last message); the owner picks, and Step 5, item 3, applies to each pick.

**Quiet and `idle` do not mean finished on agent accounts.** Pickup agents park and pin their sessions while each waits on the owner's "go". Before you offer a session to close run `parked_sessions.py --precheck` (adds `pinned`, the last entry's type and `stop_reason`, `last_tail`, which can hold customer names, and the git state of its `cwd`, read as the account never as root). Offer only rows that are not pinned, end on `end_turn`, say they are done, and have no dirty or unpushed work. Report the quiet sessions' memory as an upper bound, never as the saving.

## Step E: the gcloud account on the operator's machine

Another session can switch the operator machine's active gcloud account, and every `gcloud compute ssh` then fails with a permission error. Pick the account by a named gcloud profile for every gcloud call in this branch: pass `--configuration=<profile>` (add it to the `vmssh` helper) or set `CLOUDSDK_ACTIVE_CONFIG_NAME=<profile>` for a script. Do not switch the shared active profile, and do not put an email in the command (the desktop app pauses each such command for approval).

## Step F: after recovery, check each account's user manager

A stall can kill the per-user `systemd` manager (`user@<uid>.service`) of an account with no live login, and linger does not start a failed manager again: every user timer of that account then stops with no alert (such as usage pollers, heartbeats, or log-sync timers). `systemctl --user` as that account fails with `Failed to connect to bus`. Once SSH works, for each account:

1. Read `systemctl show user@<uid>.service -p ActiveState -p Result --no-pager`. Only `failed` needs action; leave every other state alone.
2. For a `failed` one: `sudo -n systemctl reset-failed user@<uid>.service`, then `sudo -n systemctl start user@<uid>.service`. This starts the account's configured user units and timers; it enables nothing and does not touch a Remote Control service (system units). If the start fails, stop and report the error with `systemctl status user@<uid>.service`.

For each account restarted in step 2:

3. Confirm the state reads `active` and, as that account (`sudo -n -iu <account>`, `XDG_RUNTIME_DIR=/run/user/<uid>`), `systemctl --user list-timers --no-pager` lists its timers with a next run. A blank next run on a frequent-tick timer with `SubState=running` is normal: check its last run timestamp instead.
4. Run one manual trigger of any missed periodic user service (for example `systemctl --user start <timer-service>`), and check `Result=success`.
5. Check that any session-log sync or vault export caught up the gap from its saved offsets. If it did not, report the window; do not re-run capture by hand without the owner's go.
