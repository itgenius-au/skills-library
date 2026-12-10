---
name: session-recovery
description: "Bring offline Claude Code background sessions back and clear the backlog: reconnect disconnected claude.ai sessions on their own thread (never a copy), dedupe owners, pin waiting threads, prepare owners for a bare `go`, and run a real session-wrap (done mode) on finished ones so the user can archive them. Triggers on: session recovery, recover this session, reconnect sessions, disconnected sessions, offline sessions, revive sessions, dedupe sessions, pin sessions, session backlog."
---

# Session recovery

Turns a backlog of offline background sessions into two lists: sessions ready to archive (each ends with "Session Wrap done", or with a real wrap the user ran: step 6), and owner sessions that each wait for one typed `go`.

It pairs with [`docs/claude-code-vm-setup-spec.md`](../../docs/claude-code-vm-setup-spec.md), section 11 (background sessions from scripts).

## Why sessions go offline

- A `claude --bg` session is a daemon job. The daemon retires it after **8 h idle** when bridged (`--remote-control`), 1 h when plain: `[bg] bg retire <short>: settled|idle-prompt, idle 8h` in `~/.claude/daemon.log`. There is no setting for this time.
- Sessions the user starts from claude.ai, the app or the desktop are served by the persistent Remote Control host ("host-managed") and are never retired. They go offline when the host loses them: when the account's sign-in fails, or when the host restarts (a unit restart drops every attached session). See "Host-managed sessions" below.
- A retired session keeps its transcript and thread. Typing in its thread does **not** wake it: the message waits until something resumes it, then it is delivered right after the wake.
- **The keep-alive is a pin.** The daemon skips any short id listed in `~/.claude/jobs/pins.json` (`reason: "pinned"`). Write it only through the pin helper (`scripts/session_pin.py`, which takes the CLI's `pins.json.lock`). A pinned idle session costs no tokens and about 160-200 MB RAM (workers after long sessions can hold 240-360 MB RSS). Watch the cap: when it is full, new pins are refused (`WARN REFUSED ... cap N reached` in the pin log) and sessions go stale again.
- **To start a NEW bridged background session from a brief file**, use `recovery.py start` (it names, pins and prints the thread link).
- **When you start a background session by hand (`claude --bg ...`), pin it in the same step** (`python3 scripts/recovery.py pin <short>`), so it does not close after 8 hours idle while waiting on the user.

## Host-managed sessions (sign-in loss and gone environments)

When a Remote Control account loses its claude.ai sign-in, its host stops the session workers. Once the sign-in is fixed, the host serves most sessions again when opened, though some stay offline until each gets one message. (Do not restart the host unit just to fix a sign-in.)

- **How to tell.** The session has no job in `~/.claude/jobs` (the account may have no `jobs` folder). `get_session` shows `connection_status: disconnected`, often with `external_metadata.last_init_error.error_kind: computer_unreachable`. The host's journal shows `Failed to refresh session cse_<id> token: Remote Control is only available with claude.ai subscriptions`, then `Session failed: Process exited with error cse_<id>`.
- **Fix the sign-in first** with [`claude-vm-ops`](../claude-vm-ops/SKILL.md) ("needs to sign in again"). A session that stopped in the middle of a turn belongs to that skill's resume-casualties step: the owner sends its failed message again. The steps below are for idle sessions only.
- **Most scripts do not see these sessions.** `list_sessions` rows can lack `connection_status`. A row with a VM job is decided from its local worker, but a host-managed session has no job, so `inventory` prints it as an `UNKNOWN` line and exits 3. `queue-check`, `resume`, `read` and `wrap-wait` work only on sessions with a VM job, so steps 2 to 4 below are by hand:
  1. **Inventory:** save `get_session` for each `UNKNOWN` session and run `inventory` again with those files after the pages (a later file fills the missing field). The rows that read `disconnected` are the offline ones. They are not step 1.3's "archive by hand" rows.
  2. **Queue check:** read each thread with `list_events` (`kinds: ["user"]`), as in step 2, and skip any session with a human message after its last turn. A clean read does not clear it: if `updated_at` is later than the last turn, treat the session as flagged (step 2).
  3. **Wake:** fill in `references/pickup-prompt.md` (`{MARK}` = the `review_marker`), or `references/review-prompt.md` for the read-only review (`{DUPES}` = blank, or the dupes text). Send it with `SendMessage` to the session's `ListAgents` name. The host starts the worker in about 15 s (`claude.exe --print --sdk-url .../cse_<id>`, parent = the host's `claude remote-control`), and the init error clears. No pin is needed: the host does not retire idle sessions.
  4. **Read the reply** with `list_events` or in the thread. For a review, check by hand that the turn's tool calls were read-only.
- **If no worker starts within 60 s,** do not send again and do not reattach: the prompt is queued, and it runs on the next wake. Check the sign-in and the host's journal, and tell the user the wake is pending.
- **When the environment is gone (a reboot or a long outage gave the host a new environment id), a message never arrives.** `SendMessage` reports "delivery is queued until that machine reconnects", and the host starts no worker. Compare the session's `environment_id` (`get_session`, or the host's journal banner from before the outage) with the host's current banner: different means gone. Then resume its transcript as a bridged background job with `recovery.py resume-transcript`. Run each sub-step as the session's account. From another account use a login shell so `claude` is on its PATH, and pass values as arguments, never inside quoted shell text: `sudo -n -u <account> -H bash -lc 'python3 -u <recovery.py> resume-transcript "$@"' _ --queue <file>` (`-u`: a log file shows each wake as it happens). A file you cannot read is "cannot tell" (hard rule 3): stop. A `sudo` "a password is required" means unknown, not failed.
  1. **Load gate:** `resume-transcript` runs the same gate as `resume` before each wake (`MemAvailable` under 2 GiB, or the 1-minute load over 3 times the CPU count, or either unreadable: `REFUSE <title>: load gate: ...`; `--ignore-load-gate` overrides). With `--queue` it also waits, before each wake, until the 1-minute load is under 2 per CPU (a `WAIT load ...` line every 20 s), leaves 30 s between wakes, and stops with `GAVE UP waiting for load before: <title>` (exit 3) after 20 minutes (`--ignore-load-gate` also skips this wait). After a mass stop, wake through a queue, one at a time.
  2. **Queue check (yours, before every resume):** sub-step 2 above (`list_events`). A flagged session waits until the user says in this conversation that it may run. Run it in full BEFORE the resume: page `list_events` back with no `kinds` filter (page-open `initialize` events are `control_request` events, so a `kinds: ["user"]` read never shows them), past those events, until you reach the session's last turn, because the newest page can hold only page opens going back many days. Two things move `updated_at` with nothing typed: a `peer_message_hold` event (a cross-session message held, then dropped as expired 5 minutes later; never delivered) and a scheduled task firing into the dead thread (`last_fired_at` matches `updated_at` to the second, with no event in the thread). Name which one it was. A message queued in the old thread is not delivered to the resumed job, which runs in a new thread.
  3. **Find the transcript:** `python3 scripts/recovery.py find-transcript --session-id <uuid> --created-at <the session's created_at> --title "<title>"`. It searches `projects/*/*.jsonl` (sub-agent files and title-only rename stubs skipped) by id first, else by custom title, else by a first timestamp within 90 seconds of `--created-at`, and prints one `CANDIDATE <id|title|time> <path> first=... last=... cwd=<last cwd> size=... start=<start folder> resume_from=<folder>` line per match. `start` is the transcript's first `cwd`, checked against its project folder name (`unknown` when they differ). `resume_from` is the start folder when it differs from the last `cwd` and is an existing, trusted folder, else the last `cwd`. Exactly one candidate is exit 0: its file name without `.jsonl` is the local session id, and `resume_from` is the `--cwd`. Zero or several is exit 3 and never a pick: stop and ask the user.
     - **The thread itself names the transcript.** The session's `list_events` init events carry the local session id (`session_id`) and often the worktree path: pass it as `--session-id`. This is stronger than title or start time (compacted or continued transcripts start later than `created_at`). Confirm by comparing the thread's last `result` event timestamp and the transcript's last entry.
     - **A session started from claude.ai has no title in its transcript.** Title search finds nothing, so start-time match is the fallback. Check that the candidate's first typed message fits the title's subject.
     - **Confirmation is weaker for a title or time match.** No `cse_` id is in these transcripts, so state that the match could not be confirmed by id before resuming.
     - **Two copies with the same last turn** (a main-checkout folder and a worktree folder; exit 3 with two `CANDIDATE id` lines): take the fuller worktree copy and resume from the worktree. A second file starting near the same minute with a different first message is another session: reject it.
  4. **Live check:** `resume-transcript` reads `~/.claude/sessions/<pid>.json` right before the wake. A live pid that names the id prints `REFUSE <title>: live process <pid> holds <id>`; a record it cannot read while its pid runs prints `REFUSE <title>: cannot tell ...` (hard rule 3). Report the pid and its parent to the user; no flag overrides it.
  5. **Resume, as the session's account:** `python3 scripts/recovery.py resume-transcript --cwd <cwd> --title "<title>" --session-id <local session id>`, or for many sessions a TSV file with `cwd<TAB>title<TAB>session id[<TAB>prompt file]` lines and `resume-transcript --queue <file>`. Every value is passed to `claude --bg --remote-control --name <title> --resume <id> <prompt>` as a plain argument with stdin closed and no shell. The wake text is `references/pickup-prompt.md`; `--prompt-file` or a fourth TSV column overrides it. Never put a `go` in it (hard rules 1 and 2): an approval word alone (`go`, `yes`, `ok`, ...) is refused. Each wake first prints a `NOTE queue check` line as a reminder that sub-step 2 must already be done.
     - **Success** is a `backgrounded · <new short id> · <title>` line (a new short id and thread are expected for a gone environment). The command waits up to 60 seconds for `bridgeSessionId`, pins the new job and prints `PIN <short> rc=...`, then prints `LINK <short> https://claude.ai/code/session_<id>`, or `LINK <short> unknown`. A refused pin makes exit non-zero at the end without stopping a queue; re-pin later with `recovery.py pin <short>`. The queue ends with `QUEUE DONE <n> resumed, <n> refused or failed, <n> pin(s) refused`.
     - **`REFUSE <title>: missing cwd`:** rebuild the worktree first in the repo's main checkout as the session's account (never as root) with `git worktree prune`, then `git worktree add <path> <branch>`.
     - **`REFUSE <title>: ... started a copy`:** a live process held the session. Stop the new job with the printed `claude stop <id>` as the account (an auto-mode session cannot run it, so hand it to the user) and do not relaunch in this run.
     - **`REFUSE <title>: Workspace not trusted: main checkout <path> has no trust key`:** a worktree uses its main checkout's trust key; a nested repo uses its own main checkout. When `--cwd` is untrusted (or lacks the transcript) and the transcript's start folder is a different, existing, trusted folder, `resume-transcript` uses the start folder (`FROM-START`) and changes no trust key. Otherwise re-run with `--fix-trust`: it sets `projects["<main checkout>"].hasTrustDialogAccepted` in `~/.claude.json` (or `$CLAUDE_CONFIG_DIR/.claude.json` / legacy `.config.json`) with a timestamped backup and atomic replace.
     - **After the resume:** `python3 scripts/recovery.py job-states <short...>` prints `short | name | state | detail | link`; `--wait-settled <N> --timeout <seconds>` exits when N more jobs read `blocked` or `done`. After ~2 minutes, read each session's first reply and report what it did.
     - **Permission mode:** `resume-transcript` passes the session's last `permissionMode` from its transcript (`default` maps to `manual`) and prints a `MODE` line (`--permission-mode none` passes no flag; `--permission-mode <mode>` overrides). `resume` (for an existing VM job) passes no mode flag unless asked (`--permission-mode transcript` or a mode). Always read the new job's actual mode back from its transcript after the first live resume.
  6. The old thread stays offline with any queued message in it; the user re-types anything queued into the new thread and archives the old thread.
- **The host is `Connected` and serves sessions, but the web picker shows its environment offline:** finish any running recovery first, then see [`claude-vm-ops`](../claude-vm-ops/SKILL.md) before restarting the host unit.
- **Never reattach a session whose environment is live.** `get_session` gives the session's `environment_id`; compare with the host's journal banner (`claude.ai/code?environment=env_...`). `claude remote-control --session-id` steals the session from the host's worker and can pin the environment's session limit to 1 until the host restarts cleanly. Reattach is only for a session whose environment is gone, and even then prefer `resume-transcript`.
- **After the wake, `SendMessage` refuses the claude.ai title** ("a session record on this machine now claims that identity"): verify `~/.claude/sessions/<pid>.json` belongs to a `--sdk-url .../cse_<id>` worker under the host, then send to its local `ListAgents` name and ref, prefixed with "If you are not session <id> ('<title>'), reply WRONG SESSION and do nothing."

## Hard rules

1. **The pickup prompt is the standard wake and is NOT read-only.** The session re-checks its item, then posts a new plan or runs a full wrap. Its own rules hold risky actions (sends, money moves, deletes) for a typed `go`. The read-only **review** is opt-in (`--prompt review`): nothing is sent, paid, changed, committed, or archived.
2. **Never relay an approval.** A session counts an approval only when the user types it in its own thread; a relayed `go` is refused. Never wake a session with `go` text either. Relay data and plan changes; the user types `go`.
3. **Resume only offline sessions.** `claude --bg --resume` on a live session starts a COPY with a new id and thread. Message a live session with `SendMessage` instead. `resume` also refuses when a live process's session record cannot be read (`cannot tell`). No flag overrides this. If the CLI reports it started a copy, stop the copy (`claude stop <id>`).
4. **Check for queued messages before a wake.** A message typed while offline is delivered after the wake and runs with the session's permissions. `resume` refuses a flagged session (step 2).
5. **Batches of about five, duplicates first.** One proposed owner per duplicate group; under `--prompt review --dupes <file>`, others review as DUPLICATE and list only what the owner lacks. Under the default pickup wake, wake the owner only and leave the others offline until its plan lands.
6. **"Session Wrap done" means a real wrap.** A finished session runs [`session-wrap`](../session-wrap/SKILL.md) in done mode and puts the line "Session Wrap done" after its summary, followed by the skill's own closing line ("You can archive this conversation now." means DONE; "Not ready to archive: ..." or "Next session starts fresh." means HELD). Typing the line alone is not a wrap. A wrap the user asked for directly has no such line: step 6 says how to read it.
7. **Archive is the user's click.** Do not archive sessions yourself unless your environment explicitly supports it under an approved workflow.

## Config (optional)

Copy `templates/session-recovery.config.example.json` to `~/.claude/session-recovery.config.json` (or set `SESSION_RECOVERY_CONFIG`) to override defaults. Every key is optional:

| Key | Default | Use |
|---|---|---|
| `work_dir` | `~/.claude/session-recovery` | inventory and scratch files |
| `default_cwd` | `~` | cwd for a job that has none |
| `pin_helper` | bundled `scripts/session_pin.py` | pin helper script |
| `pin_cap` | 50 | cap for the bundled helper (`SESSION_PIN_CAP`) |
| `review_marker` | `RECOVERY REVIEW v1` | first words of the wake prompt, used to find the reply |

`CLAUDE_CONFIG_DIR` moves the `~/.claude` folder `recovery.py` and `session_pin.py` read. Run them as the OS account that owns the sessions (`sudo -iu <account>`), one account per run.

## Steps

### 1. Inventory
1. `list_sessions` (`claude-code-remote` MCP, `mine: true`, `limit: 100`), paging with `after_id`. Save each page to a file (or write non-archived rows inline as `{"data": [...]}` with `id`, `title`, `session_status`, `created_at`, `updated_at`, `origin`, and `connection_status`).
2. `python3 scripts/recovery.py inventory --sessions <page files...>`: keeps non-archived sessions that read `disconnected`, plus rows with no `connection_status` whose VM job has no live worker. Joins each to its VM job (`~/.claude/jobs/*/state.json`). Any row with no `connection_status` that this machine cannot decide prints `UNKNOWN` and exits 3; save `get_session` for it and pass those files after the pages.
3. Rows with no VM job are desktop, IDE or old host sessions: list them for the user to archive by hand (unless served by a live Remote Control host: see "Host-managed sessions").
4. For "why did this one go offline": `grep "bg retire <short>" ~/.claude/daemon.log` and the pin log (`~/.claude/session-pin/pins.log`).
   - `settled` means the session had finished (`done`); `idle-prompt` means it waited at a prompt without a pin.
   - Check any auto-pin cron (`crontab -l` for that account) and ensure `SESSION_PIN_CAP` matches what you expect.
   - For a host-managed session, check systemd unit restarts since `updated_at` (`journalctl _PID=1 UNIT=<unit>.service MESSAGE_ID=39f53479d3a045ac8e11786248231fbf --since "$(date -d <updated_at> '+%Y-%m-%d %H:%M:%S')"`), keeping in mind journal retention limits.
   - Before telling the user a session waits on them, read `~/.claude/jobs/<short>/state.json` (`state`, `detail`).
5. Group duplicates by item (same task id, same alert, same customer/ticket). Group also by distinctive ids appearing 3+ times in each transcript, and read each candidate's last reply before calling it a copy. Owner = newest session made to carry the open items, else most recently active.

### 2. Queue check
`python3 scripts/recovery.py queue-check`. A gap of 28,500 to 29,100 s between claude.ai `updated_at` and the last local transcript entry is consistent with the idle-retirement stamp (a heuristic, not proof). Any other gap is `CHECK`. **A `CHECK` row stays blocked: `resume` skips it, and only the user can clear it.**
- Read the thread with `list_events` (`kinds: ["user"]`, or no `kinds` filter to also see `control_request` page opens; page back with `before_id`) and skip any session with a human message after its last turn.
- A clean thread read narrows risk but does not alone clear a `CHECK` row; the user still confirms. Then run `resume <short> --allow-flagged` (one session at a time; exits 2 if given a batch). In auto mode, a safety classifier may deny `--allow-flagged` - if so, leave it offline and give the user the `resume <short> --allow-flagged` command with the session link.
- `no stamp to compare` is a local fault first (missing transcript or missing `updated_at`); investigate before asking the user.
- Always run `inventory` right before a wake so `updated_at` is fresh.
- `list_events` can return >100k chars and save to a file; parse with `python3 -I` and read `text` blocks (not `tool_result` blocks) for human messages.

### 3. Wake and review
1. Review only: prepare a dupes file (`{short: text}`), texts in `references/messages.md`.
2. `python3 scripts/recovery.py resume <short...>`: refuses live sessions, sessions it cannot tell are offline (hard rule 3), and flagged sessions (step 2). Runs from the session's own cwd with stdin closed, fills `references/pickup-prompt.md` by default (or `references/review-prompt.md` with `--prompt review --dupes <file>`), and pins each good wake. Checks the load gate (`MemAvailable < 2 GiB` or 1-minute load > `3 * CPUs`; `--ignore-load-gate` overrides). Prints `LINK <short> https://claude.ai/code/session_X` or `LINK <short> unknown`, and `MOVED <short> old=<link> new=<link>` if the thread moved.
3. `Workspace not trusted`: trust the MAIN checkout key in `~/.claude.json` `projects["<main checkout>"].hasTrustDialogAccepted = true` (backup + atomic replace), then `resume <short> --nudge` (add `--prompt review` if review was sent). Note the queue gate applies to `--nudge` too.
4. About 2 minutes after the wake, read `get_session`. If `requires action`, find the pending command (`list_events` with `kinds: ["control_request"]`) and show it to the user to approve in that thread. Keep its pin and exclude it from step 3.5 / PREP / WRAP until answered.
5. For a review: `python3 scripts/recovery.py read --wait 570 <short...>`, verify tool calls were read-only. For a pickup wake, read the reply with `read` (no `--wait`) or `last-reply "<review_marker>" <short...>`.

### 4. Report to the user
Per batch: archive-now list (links `https://claude.ai/code/session_<id>`), each owner's verdict or new plan or wrap state, decisions with a **Recommend:** each, anything flagged. Lead with what matters most (money at risk, unanswered request, duplicate that would act twice).

### 5. Prepare each owner for a bare `go`
Send each owner a PREP message (`references/messages.md`): not an approval; fold in the merged plan and any data found; post the final plan ending with `Reply "go" to run this plan, or tell me what to change.` Split work so no two sessions do the same cleanup. Before preparing any financial action (refund, charge, payout), check every relevant payment system/ledger so it cannot pay twice.

### 6. Real wraps for finished sessions
**First, check for an earlier wrap.** Read the thread for a "Session Wrap done" line or a wrap the user already asked for, and do not send it twice.
- It counts only when it is the latest word (`You can archive this conversation now.` with no later user message).
- A wrap that ended held (`Not ready to archive: ...`, `Next session starts fresh.`, or a `Reply "go"` line) waits on the user: keep the pin and send nothing.
- `wrap-wait` judges only the latest reply and requires the mark; for a user-requested wrap, read the thread with `list_events` instead.

Send the WRAP message (`references/messages.md`), keep pinned while it wraps, and run `python3 scripts/recovery.py wrap-wait --mark "run a real session wrap" <short...>`. Leave DONE sessions pinned until the user archives them (or an automated archive-aware pin sweep unpins them). Collect captures proposed for the same files into one change.

## Sending to sessions that share a name
`ListAgents` names collide and refs change on every wake. Re-run `ListAgents` before sending, and send to every matching ref with a per-id prefix ("IF YOU ARE <short> ..."; others reply "WRONG SESSION" and do nothing).

## Gotchas
- **A signed-out claude.ai connector is signed out for every session.** Pass the needed data as text instead.
- **Sessions started by cron run in `cron.service`, not per-account user slices,** so per-account memory limits do not cap them. Size the pin cap against `MemAvailable`.
- **A CLI auto-upgrade restarts the daemon** (`self-restarting for upgrade` in `daemon.log`); it adopts live workers and keeps pins.
- **Restarting an account's Remote Control unit stops every background job in its cgroup, pinned or not.** Threads show `worker_shutting_down`, `daemon.log` has no `bg retire`, and the next start logs `bg adopt: adopted=0 ... dead=<N>`. Explain the one cause once; each `CHECK` row still follows step 2.
- **`wrap-wait` reads only the latest reply.** A user reply or queued message after the wrap reopens the session (`RUNNING`). Without `--wait`, `wrap-wait` checks once and returns immediately; pass `--wait <seconds>` (e.g. `1200`) for long wraps.
- **A host-managed session that was archived and reopened may not wake on a message.** Its thread shows `control_request` `end_session` (`reason: archived`) followed only by `initialize` events. Do not send repeatedly; if already wrapped near context limit, continue in a new session from the wrap's records.
- **`pgrep -f <cse id>` matches your own shell.** Use a bracketed pattern like `pgrep -af 'sdk[-]url.*cse_<id>'`.
- **An offline VS Code / laptop Remote Control session** (`SESSION_STATUS_PENDING`, origin `claude_code_vscode`, tag `remote-control-sdk`) has no job on your VM and may be months old (page `list_sessions` past its `created_at`). **Send it nothing** (it would queue and run when that machine reconnects). Read its thread with `list_events` (or check [`session-vault-search`](../session-vault-search/SKILL.md) if enabled), check live PR/branch state read-only, summarize it for the user as "summarized" (not "wrapped"), and tell the user it can be archived.
- **Check "offline" against the process, not the sidebar or `claude agents --json`** (which still lists stopped jobs as live). Check `~/.claude/sessions/<pid>.json` with a live pid, as `inventory` does.
- **Wake in batches gated on load and memory.** Waking 10-35 sessions concurrently spikes load and triggers pin refusals (`PIN: rc=3 ... REFUSED` when `MemAvailable < 8 GiB`). Wait for load to settle (<2 per CPU) between wakes and check `PIN` lines after each batch.
- **`read --wait N` prints nothing until it finishes.** Keep batches small or use `last-reply`.
- **Name sessions for the user as claude.ai links** (`https://claude.ai/code/session_<id>`) alongside titles, not bare short ids.
- **A job reading `blocked` with detail `go` may already be working.** Check `get_session`: `running` means working; `requires action` means a pending permission prompt (`list_events` `control_request`).
- **`resume` skips `missing cwd` when a worktree folder was removed.** Run `git worktree prune` and `git worktree add <path> <branch>` in the main checkout before retrying; never create an empty directory.
- **A VM job wakes in its saved folder, not the folder `resume` ran from.** A `Workspace not trusted` error points at that session's own main checkout trust key.
- **A renamed worktree session can fail with "No conversation found with session ID".** Renaming from another workspace writes a one-line title stub in that workspace's project folder; the real transcript stays intact in the worktree's folder.
- **A Remote Control host can drop `bypassPermissions` on worker restart** (`--permission-mode bypassPermissions dropped: session may be unattended`), and a resume started from a session with `CLAUDE_CODE_BRIDGE_CHILD_HELD_TO_AUTO=1` comes up in `auto` mode regardless of flags (`SESSION_ATTENDED=0` alone does not). Check `env | grep -E 'HELD_TO_AUTO|SESSION_ATTENDED'` before a batch, warn the user if held to auto, and read back each resumed job's actual `permissionMode` from its transcript.
- **A queue log without `python3 -u` stays buffered until the queue ends.** Use `-u` and check `recovery.py job-states <short...>`.
- **A transcript does not prove who sent a message.** `claude --bg --resume <id> <prompt>` stores the wake prompt with `origin.kind: "human"`. Verify any claimed `go` in `list_events` after the session's last reply before the wake.
- **`claude stop <short>` from an auto-mode session may be blocked by the safety classifier.** In that case, give the user the session titles, links, and `for s in ...; do claude stop "$s"; done` loop to run.

## Files
- `scripts/recovery.py`: `inventory`, `queue-check`, `resume`, `read`, `last-reply`, `wrap-wait`, `pin`, `unpin`, and for a gone environment `resume-transcript`, `job-states`, `find-transcript`, `start`. Tests: `scripts/test_recovery.py`.
- `scripts/session_pin.py`: pin helper (`add`, `remove`, `list`, `sweep`; CLI lock; cap; 8 GiB memory guard; never evicts). Tests: `scripts/test_session_pin.py`.
- `references/pickup-prompt.md`: the standard wake prompt (`resume`, default).
- `references/review-prompt.md`: the read-only RECOVERY REVIEW v1 wake prompt (`resume --prompt review`).
- `references/messages.md`: dupes, PREP, WRAP, review-only wrap and review nudge texts (the pickup nudge is `nudge_text()` in `recovery.py`).
- `templates/session-recovery.config.example.json`: optional config template (`~/.claude/session-recovery.config.json`).
