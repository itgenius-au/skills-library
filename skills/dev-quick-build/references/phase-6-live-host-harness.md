# Phase 6: executed harness for a script that changes live host state

**A script that changes live host state gets an executed harness leg.** When the diff
includes an ops script that edits crontabs, sudo-owned files, systemd units, or another user's home
on a live host, static review is not enough. The test-adequacy agent (not an extra agent) also RUNS
the script's real stages on a
disposable Linux host that simulates the target: the happy path, rollback, an abort midway then
rollback, a re-run after an interruption, every guard, and injected read failures. Simulate the
target for real (its users, cron, sudo, flock, file modes); stub only external services (the CLI
the script drives, your git host, cloud APIs, SaaS APIs). Choose the host in this order:
1. An ephemeral spot / preemptible cloud VM in a sandbox project of your own (for example on
   GCE, configured via `--project` or `~/.claude/dev-quick-build.config.json`), created with
   `--provisioning-model=SPOT`, `--max-run-duration=2h` and `--instance-termination-action=DELETE`,
   so it deletes itself even if the session dies. Delete it when the panel ends and confirm it is gone.
   You need no SSH: pass the harness as the VM's startup script (`--metadata-from-file=startup-script=<file>`),
   create the VM with `--no-service-account --no-scopes --no-address`, and read its result lines with
   `gcloud compute instances get-serial-port-output <vm> --zone <zone> --start=<offset>` (each call prints
   the next offset). No key goes into any metadata. With `--no-address` the VM has no internet unless the
   project's network has Cloud NAT, so the harness uses only what the image ships (`bash`, `python3`, `sudo`,
   `cron`, `flock`) and carries its stubs inline. This also suits a builder with no sudo and no user
   namespaces (`unshare -r` refused), who cannot fake a root host locally. Traps: an empty read only means
   no new output at that offset yet, so poll for a sentinel line (for example `HARNESS DONE`) with a
   deadline, and treat a missing sentinel as a failed harness; a console line can appear more than once, so
   give each result line a scenario id and count distinct ids, never halve or dedupe raw counts; a stub
   that runs as another user through `sudo` needs a log it can write; and list the project's VMs as a
   positive control before you call the harness VM gone.
2. A GitHub Actions Ubuntu runner (`workflow_dispatch` in a scratch repo).
3. Local Docker, only when the operator agrees.

Never the operator's laptop by default, and never the production host. Execution finds what
reading cannot (a rollback-then-retry deadlock, a non-atomic backup, a gate that passes on a
failed read), so re-run the harness after each fix.

**A timing feature gets one real-time scenario.** A stub clock can pass while the deadline arithmetic is
wrong. Keep at least one harness scenario per timing feature (a wait, a retry, a deadline) that runs on
the real `date` and `sleep`.

**A spot VM recipe with no SSH.** To the spot and self-delete flags in item 1, add
`--no-address --no-service-account --no-scopes`. Pass the harness as the `startup-script` metadata and
the code under test as a base64 tarball in a second metadata key (`--metadata-from-file`; each encoded
value has a 256 KB limit). The harness reads the tarball from the metadata server, prints one `PASS <name>`
or `FAIL <name>` line per check and a last `DONE pass=<n> fail=<m>` line. Poll
`gcloud compute instances get-serial-port-output` for that last line with a time limit. Then delete the
VM, also when the limit passes, and confirm it is gone. A poll that gets "not found" means a preempted
or self-deleted VM: nothing is left behind, so create it again. No firewall rule, key, or login is needed.
The flags remove the external IP and the service account, and outbound access still depends on the network
(Cloud NAT gives one), so ship every dependency in the tarball. The Ubuntu 24.04 image already has `cron`,
`flock`, `python3`, and `runuser`.

`scripts/harness-vm.sh` (beside this skill's `SKILL.md`) runs that recipe:
`harness-vm.sh --harness <file> [--bundle <file>]`. You write the harness; the script creates the VM,
polls, saves the serial log, prints each `FAIL` line once and the `DONE` line, then deletes the VM and
confirms it is gone. A `describe` whose "not found" error names that VM is the script's positive control,
in place of the VM list above. Its header lists the options and exit codes.

**Systemd units and timers in a spot VM:** real `systemd` can accept or self-heal certain broken unit/timer
faults (`enable --now` exiting 0 on a unit naming a missing service; a mask in `~/.config/systemd/user` not
holding; a stopped user manager coming back under `sudo -iu` via `pam_systemd`). Prove those failure paths
with stubs and mutants, use the real VM for the happy path and "never writes X" checks, and stop after two
VM runs that do not produce the failure.

**Common harness traps:**
- **The target's guards apply on the VM too.** A helper that checks free disk/RAM can refuse on small
  machine types (e.g., `e2-small`); size `--machine-type` (default `e2-standard-4`) to match.
- **A crontab file under `/root` is not readable by an unprivileged test user.** Feed it on stdin
  (`runuser ... crontab - < file`, from a root shell), with a check that the starting state is present.
- **Sorted compares hide moved cron lines.** Cron applies env lines only to jobs below them, so a sorted
  compare cannot detect a job moved above an env line.
- **Test the cron daemon itself, not only `sh -c`.** Let the daemon fire the real line once (or a
  temporary `* * * * *` copy for a daily job).
- **A check that decides "the file already has this" can miss edge cases.** Test commented-out lines,
  trailing comments, dry-run forms, and substring/prefix words.
- **Re-run the harness after each fix to a step.** E.g., `systemctl enable --no-reload` sets
  `NeedDaemonReload=yes` until the next reload; `disable --no-reload` does the same. Enable units last,
  after the soak, so an abort needs no reload and a reboot cannot start a rejected build.
- **A stub proves the script, not the real CLI.** Run any real CLI call once by hand, off the deploy path,
  before the stage that depends on it.
- **A redirect can hide an abort.** In a script with an `ERR` trap, a failing `some_function > file` runs
  the trap with stdout still on that file, so the run shows only a bare exit 1. Open a saved descriptor
  early (`exec 3>&1`) and print abort lines to it, and clear the trap inside a helper's subshell so one
  failure aborts once.
