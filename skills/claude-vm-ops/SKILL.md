---
name: claude-vm-ops
description: 'Operate and safely fix a shared Claude Code VM that runs Remote Control accounts, laid out as in docs/claude-code-vm-setup-spec.md (one systemd unit and one Linux user per Claude account): slowness, hangs, high load, chat errors, a full disk, a lost or expiring sign-in, an old Claude Code version, or a new Remote Control account. Changes nothing without the owner''s approval. Not for offline claude.ai sessions (use session-recovery). Use when the VM or an account is slow, the disk is full, Claude Code needs updating, or claude.ai says an account must sign in again. Triggers on: claude vm ops, vm triage, claude vm slow, vm hung, cpu maxed on the vm, high load on the claude vm, remote control sessions sluggish, clean up the vm, check the claude vm, needs to sign in again, vm signed out, claude vm login expired, sign-in expiring, token expiry check, claude vm disk full, no space left on device, increase the disk on the claude vm, grow the vm disk, update claude on the vm, claude update held, restart remote control onto the new version, chat errors, add a vm account.'
---

# Claude VM Ops

A shared Claude Code VM runs several Remote Control accounts. Each account is one systemd
service `claude-remote-control[-N].service` with its own cgroup memory limits (`MemoryHigh`
soft throttle, `MemoryMax` hard cap, `OOMPolicy=continue`). When the box "runs out of CPU",
the cause is often **one account over its `MemoryHigh`**, not CPU work: the kernel keeps
evicting that account's program files, it re-reads them from disk, the disk runs at its
limit, and the CPUs sit in iowait. Box-wide memory can still look fine.

This skill assumes the layout in
[`docs/claude-code-vm-setup-spec.md`](../../docs/claude-code-vm-setup-spec.md): Linux users
`claude-1`, `claude-2`, units `claude-remote-control-1`, `claude-remote-control-2`, server names
`VM-1`, `VM-2`, and a separate admin user with sudo. If your names differ, adjust the examples
accordingly.

**Sessions shown disconnected or offline in claude.ai are not this skill: use
[`session-recovery`](../session-recovery/SKILL.md).**
It finds why each one went offline (an idle close, a host restart, a lost sign-in), wakes it, and
pins the ones that wait on the owner. Come back here when the box itself is slow, full, signed out,
or on an old Claude Code version.

**When the box is starved (SSH logins hang or close, sessions crawl), read
`references/stalled-vm.md` now, before Step 1.** It triages from metrics and logs with no SSH, and
keeps every remote check light. After the box recovers, run its Step F: a stall can leave an
account's `user@` manager failed, which stops that account's timers with no alert.

**When chats on the VM show errors, read `references/new-chat-errors.md`.** It finds failed chats
in each server's journal, which Steps 1 to 6 do not read.

## Rules

- **Measure before you act.** Never kill, stop, or change a limit on a guess.
- **Read-only until the owner says go.** Present findings and numbered decisions, each with a
  recommendation. Every kill, `claude stop`, and `set-property` needs an explicit approval.
- **Never stop or message a live session to "check on it".** Sessions can run with
  `bypassPermissions` or `auto` and nobody watching. A wake also delivers any message queued in
  the thread, and several may be waiting on a money or access "go". Read the transcript instead
  (Step 4).
- **Never restart a Remote Control service** to fix slowness. A long outage releases its
  environment and orphans every attached session. The one exception is a deliberate, gated,
  same-login restart onto a new Claude Code version, with approval (see
  `references/update-claude-code.md`).
- **Never scan other accounts' transcripts on the box.** Use an external session log or vault if
  your setup keeps one (for example `session-vault-search`). Never start a `sudo` command in the
  background: it outlives the Bash tool's stop and runs on under PID 1.
- **A negative result needs a positive control.** "0 matches" from a filter is not a finding
  until the same filter matches a known live process.

## Setup

Take the VM coordinates from your VM runbook (or
[`docs/claude-code-vm-setup-spec.md`](../../docs/claude-code-vm-setup-spec.md)). Always SSH as
the admin user, then `sudo -iu <account>` if needed. Never SSH directly as `<account>` if OS Login
grants passwordless sudo.

```bash
VM=<vm-host-name-or-ip>; ADMIN=<admin-user>
vmssh() { timeout 170 ssh "${ADMIN}@${VM}" "$*"; }
vmcp()  { scp -q "$@" "${ADMIN}@${VM}:vm-ops/"; }   # copy local files into vm-ops in the admin's home
```

Every later command uses `vmssh` and `vmcp` (except cloud-provider worked examples). If your tunnel
uses another transport (such as `gcloud compute ssh ... --tunnel-through-iap`), change these two
helpers and nothing else. Put a `timeout` on every SSH call: a thrashing box can hang the session.
On macOS there is no `timeout` (and often no `gtimeout`), so `vmssh` fails with "command not found":
drop it from the helper and set the tool's own timeout (about 170 s) on each call instead.

Check passwordless sudo before Step 1:

```bash
vmssh 'sudo -n true' && echo "sudo ok"
```

## Step 1: Snapshot the box

Start light: one quick read with no `sleep`, and only a one-line `ps` state count.

```bash
vmssh 'uptime; nproc; free -h; echo "D-state: $(ps -eo stat= | grep -c ^D)";
  cat /proc/pressure/cpu /proc/pressure/memory /proc/pressure/io | grep some;
  systemctl --failed --plain --no-legend'
```

- **Starved box** (load above 4 times the vCPU count, or under 4 GiB available): stop here. Read
  `references/stalled-vm.md` before any other remote check.
- **Failed `user@<uid>.service`:** that account's user timers have stopped, with no alert. Run
  `references/stalled-vm.md` Step F once the box is calm. Report any other failed unit.
- **Calm box:** run `vmssh 'vmstat 5 3'`, then read the table.

Read it:

| Signal | Means |
|---|---|
| Load far above vCPU count, many procs in `D`, `vmstat` `wa` high, `bi` near the disk max, `id` 0 | Disk thrash. Go to Step 2. |
| `us` high, `wa` near 0, many runnable (`r`), few `D` | Real CPU load. Go to Step 3. |
| Swap full, box `available` memory near 0 | Box-wide memory pressure: all accounts suffer. Steps 2 and 5. |

On a shared Claude VM swap can stay full for days even with plenty of available memory, so full swap
alone is not pressure: read `available` and memory PSI. A spawn or pre-flight gate keyed on swap
percentage can block indefinitely on such a box unless configured to ignore swap.

## Step 2: Find the throttled account

```bash
vmssh 'for c in /sys/fs/cgroup/system.slice/claude-remote-control*.service; do
  s=$(basename "$c"); h1=$(grep ^high "$c/memory.events" | cut -d" " -f2); sleep 15
  h2=$(grep ^high "$c/memory.events" | cut -d" " -f2)
  echo "$s mem=$(( $(cat "$c/memory.current")/1048576 ))MB high=$(( $(cat "$c/memory.high")/1048576 ))MB throttle_15s=$((h2-h1)) mem_psi=$(head -1 "$c/memory.pressure" | cut -d" " -f2) io_psi=$(head -1 "$c/io.pressure" | cut -d" " -f2)"
done'
```

An account whose throttle counter climbs by thousands in 15 s, with memory near its `high`
and its own pressure high while the others read 0, is the cause. A CPU cap will not fix it.

## Step 3: Look for rogue processes

Run each check and report what it finds, sized in MB and CPU:

```bash
vmssh 'echo "== orphaned codex sandboxes ==";
  ps -eo pid=,ppid=,user=,etimes=,pcpu=,rss=,args= | awk "\$(2)==1 && \$(7)==\"codex-linux-sandbox\"";
  echo "== user-account orphans (PPID 1) ==";
  ps -eo pid=,ppid=,uid=,user=,etime=,pcpu=,rss=,args= | awk "\$(2)==1 && \$(3)>=1000" |
    grep -v -E "systemd --user|bash -c while|daemon run|bg-pty-host|remote-control --name|sd-pam|dbus-daemon|codex-linux-sandbox" | cut -c1-200;
  echo "== big non-session processes (>800 MB) ==";
  ps -eo pid=,user=,etime=,pcpu=,rss=,comm=,args= | awk "\$(5)>819200 && \$(6)!=\"claude.exe\"" | cut -c1-200;
  echo "== hung tests (>3 h, <1% CPU) ==";
  ps -eo pid=,ppid=,user=,etimes=,pcpu=,rss=,args= | awk "\$(4)>10800 && \$(5)<1 && /pytest|python -B -|python -c/" | cut -c1-200;
  echo "== dev servers listening ==";
  sudo -n ss -ltnp | grep -E "node|vite|npm|python" | grep -v 127.0.0.53'
```

Known leaks:
- **Orphaned `codex-linux-sandbox` trees** (PPID 1, 0% CPU) pile up while review swarms run.
  Their `comm` is `codex` and their `/proc/<pid>/cmdline` contains newlines: match on `args`,
  never on `comm` or on a `cut` of the cmdline. They are small (about 1 MB per tree): killing them is tidying, not a memory fix.
- **Detached test harnesses** (a `pytest` with PPID 1 from a session scratchpad, no timeout).
- **Orphaned `vite preview` / dev servers** left by a finished session.
- **Parked background sessions** (`claude bg-spare --bg-spare ...`). Most are registered sessions,
  not spares, and about 100 of them can hold about 30 GB. Do not kill them: `references/stalled-vm.md`,
  Step D, says how to tell them apart and how the owner picks which to close.
- **Cron pollers without a lock** (no `flock -n` and no `timeout` on the cron line). On a thrashing
  box each copy takes minutes to start, so copies pile up. Look for many cron children with the same
  command.
- **An orphaned root `sudo find` or `grep` over transcripts** (PPID 1, hours old, high CPU). The
  shell tool's time limit stops the shell, but a command under `sudo` can survive and move to PID 1.

The Step 3 command above does not look for the last two leaks: its orphan filter skips root, and a
poller's parent is `cron`, not PID 1. Use the cron-children and root PPID 1 checks in
`references/stalled-vm.md`, Step C.

Positive control before reporting "none": run the same filter without its age or CPU condition
and confirm it matches something live.

## Step 4: Inventory the sessions (read-only)

Copy `scripts/vm_sessions.py` into a private `vm-ops` folder in the admin's home on the VM, and
run it as root from there. Never run a root script from `/var/tmp`: any account can create the
file name there first, the copy then fails (`scp: Permission denied`), and root would run that
account's file. **Stop if the copy fails.** Always pass `-I`, so Python does not import a module
from the script's folder or the current folder.

```bash
vmssh 'mkdir -p -m 700 vm-ops'
vmcp "${SKILL_DIR}/scripts/vm_sessions.py"
OUT_DIR=$(mktemp -d "${TMPDIR:-/tmp}/vm-sessions.XXXXXX"); echo "$OUT_DIR"
vmssh "sudo -n python3 -I vm-ops/vm_sessions.py" > "$OUT_DIR/sessions.jsonl"
```

Read `$OUT_DIR/sessions.jsonl` and **delete the folder when you are done** (`rm -r "$OUT_DIR"`).
Do not paste its text into a ticket, a commit or a chat. The script replaces token-like strings with
`[REDACTED]` before it cuts the text (the same patterns as `scan_casualties.py`, so a long path or
URL goes too); anything else a session said stays in the output. `python3 vm_sessions.py --help`
prints usage and does not run the inventory.

(`SKILL_DIR` = this skill's base directory, printed when the skill loads.) The script matches
session processes by binary name (`CLAUDE_SESSION_BIN`, default `claude.exe`) and maps each to its
transcript through `/proc/<pid>/fd` links of the form `/tmp/claude-<uid>/<project-slug>/<session-uuid>/`,
then reads the title, first ask, last exchange, idle time and tree size. Group by account. Flag
sessions that are waiting on the owner's "go" so no decision is lost. Do not use `claude agents --json`
for this: it can delete registry files while it lists.

## Step 5: Present decisions, then act only on approval

Offer numbered decisions, each with a recommendation, and a "go" line. Typical ones:

1. **Kill named rogue processes** (Step 3). List exact PIDs, owner, age, CPU and RSS.
2. **Give the throttled account headroom** (Step 2). First compare its limits with the other
   accounts: `systemctl show <unit> -p MemoryLow -p MemoryHigh -p MemoryMax`. A unit below its
   peers is usually drift from the limits it was built with. Recommend the peers' values before
   a number of your own, and name any build record that chose the lower limits on purpose.
   Live, reverting at reboot:
   ```bash
   vmssh 'sudo -n systemctl set-property --runtime claude-remote-control-N.service MemoryHigh=<new>G MemoryMax=<new>G'
   ```
   To keep it after a reboot run the same line without `--runtime` and read back
   `/etc/systemd/system.control/<unit>.d/50-Memory*.conf`; if a `--runtime` change is already live,
   also run the `--runtime` form with the new values so the `/run` and `/etc` copies agree. Confirm
   with `systemctl show <unit> -p MemoryHigh -p MemoryMax`. A persistent change leaves
   `NeedDaemonReload=yes` while the limits are already live: run `sudo -n systemctl daemon-reload`
   before any restart of that unit.
   Follow the memory budget in your VM runbook. With no budget there, keep the sum of every
   account's `MemoryMax` plus ~1 GB for the system under the box's RAM.
   A busy swarm fills any headroom it gets, so this buys time; limiting parallel reviews is
   the durable fix (check free memory and swap before launching a review swarm).
   Revert with the old values the same way (the persistent form, and the `--runtime` form too if
   a `/run` copy exists), then read back the files and the live values.
3. **Stop idle sessions** only if the owner picks them from the Step 4 list (or, for parked
   `bg-spare` sessions, which Step 4 skips, the list from `references/stalled-vm.md`, Step D).
   First check each session's worktree for uncommitted or unpushed work.
4. **Upgrade the VM** if Step 1 shows real CPU load after memory is fixed. Fetch live prices
   from your cloud provider's pricing page or billing catalog; never quote remembered rates.
5. **Add a swap file** when swap is full and the box keeps stalling. It needs no restart and
   gives headroom while the owner decides on more RAM. It does not fix the cause: too many live
   sessions. When swap is full, add swap before you offer any `MemoryHigh` or `MemoryMax` cap:
   with no swap room a cap seems to make the capped group thrash. As root, in one script that stops
   at the first failed step:
   - Stop if the new file (for example `/swapfile3`) already exists, if `/` has less than about 4
     times the new size free, or if `findmnt -no FSTYPE /` is not `ext4` or `xfs` (a `fallocate`
     file does not work as swap on btrfs).
   - Back up `/etc/fstab` (`cp -p /etc/fstab /etc/fstab.bak-<UTC stamp>`), then
     `fallocate -l <size>G <file>`, `chmod 600 <file>`, `mkswap <file>`, `swapon <file>`. If any
     fails, `rm -f <file>` (not in use yet) and stop.
   - Append `printf '\n%s\n' '<file> none swap sw 0 0' | tee -a /etc/fstab` and check with
     `findmnt --verify --tab-file /etc/fstab`. If the append or the check fails, restore the
     backup, check again, report and stop. Do not run `daemon-reload`: systemd reads the line at
     the next reload or boot.
   - Report `swapon --show`, `free -h`, the backup path and the undo: `swapoff <file>` (it moves
     the file's pages back into RAM, so only with enough `MemAvailable`; if it fails leave the
     file and the line), remove the line, delete the file.

Kill safely:
- Kill by **exact PID**. Never `pgrep -f <pattern>` inside an SSH `--command` string: it also
  matches the remote shell running the command and kills your own SSH session.
- Re-check each PID's identity (PPID, first arg, age, CPU) immediately before the kill, and put
  that same guard on **every** kill path, including a final `kill -KILL` loop for survivors.
- `SIGTERM`, wait 5 s, then `SIGKILL` only the survivors that still pass the guard.

## Step 6: Verify and record

- Re-run Steps 1 and 2. Report before and after: load, `D` count, throttle events, memory and
  I/O pressure, available RAM, `vmstat` `wa`.
- Confirm no Remote Control service restarted:
  `vmssh 'systemctl show claude-remote-control* -p MainPID -p NRestarts'`.
- Record the incident in your VM runbook: what happened, the evidence, what changed (especially
  any `--runtime` limit, which resets at reboot), and open follow-ups.

## Branches and gotchas

Each branch is in its own reference; read it when its trigger applies.

- **"Claude Code on your computer needs to sign in again"** and **sign-in due soon (re-login before the wipe)**: `references/relogin.md`.
- **Update Claude Code (restart the servers onto the new version)**: `references/update-claude-code.md`.
- **Add a Remote Control account (a new person or agent)**: `references/add-account.md`.
- **Disk full ("No space left on device")**: `references/disk-full.md`.
- **Other gotchas**: `references/other-gotchas.md`; toolchain traps for build and review sessions on the VM: `references/vm-session-toolchain.md`.
