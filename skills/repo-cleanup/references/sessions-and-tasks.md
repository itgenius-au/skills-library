# Sessions and scheduled tasks: list only

Reference for step 6 of `spring-clean-worktrees.md`. Everything here is a report. The skill never archives, stops, wakes or messages a session, and never deletes a scheduled task. The owner archives each session after checking it and its handoff, so never present a list as "ready to archive". Offline background sessions that need a wake or a wrap are `session-recovery` work.

## Sessions

Report sessions by kind, each with:

- **The claude.ai login it sits under:** `claude auth status`.
- **Its claude.ai title and link.** Read `~/.claude/sessions/<pid>.json`, field `bridgeSessionId`: `cse_X` is `https://claude.ai/code/session_X`. Local names such as `<repo>-ea` are not the claude.ai titles.
- **Its kind.** Origin `scheduled_trigger` (a title with a lightning mark) is a routine run; claude.ai groups those under the routine.

Read the registry files directly: `claude agents --json` can remove the registry files of dead sessions while it lists. A session replayed after a host restart can still hold an old open question: read its last turn summary before you call it empty.

## Old background jobs

Jobs are in `~/.claude/jobs/*/state.json` (`state`, `name`, `bridgeSessionId`). Before you say anything about a job, read `get_session` for its thread: `SESSION_STATUS_ARCHIVED` means the user already archived it and only the local job folder is left. If `get_session` fails, report the job's status as unknown.

## Scheduled tasks

1. Call `list_triggers` and follow `next_cursor` until `has_more` is false. Save each page to a file (a harness-saved page can start with an `HTTP 200` line; the script skips it). **Record the cursor:** in every page after the first, add a top-level `"cursor"` field with the exact `cursor` value you passed to fetch it. The script follows that chain to prove no page is missing; without it a set of more than one page exits 2.
2. Run `audit_triggers.py <page files...>`.
3. Report the table by flag:

| Flag | What it means | What to do |
|---|---|---|
| `DROPPED` | `ended_reason: auto_disabled_session_gone`, or the last run failed: a follow-up that never ran, with no notice to anyone | Offer a read-only rescue: do the check the task was meant to do and report the result. Lead with any that has money at stake. |
| `DISABLED-RECURRING` | a recurring task that is off with no end reason | Ask the user, or read its last run. Do not turn it on yourself. |
| `SUSPENDED` | the service suspended it | Report the reason. |
| `DUPLICATE` | same name as another task after dates and numbers are removed | Show the group; the user picks which stays. |
| `PINS-SESSION` | bound to a session by `persistent_session_id` | Archiving that session ends the task. List the session as protected. |
| `NEW-SESSION-EACH-RUN` | a recurring task that starts a new session on each run | Report the count if the user asks for a tidy. |
| `UNKNOWN` | the row could not be judged | Read that task by hand; the `ended_reason` cell says why. Never count it as clean. |

**Never delete a task.** Deleting a task deletes every session it started, and the delete tool needs a per-call approval a Remote Control session cannot show. Give the user the routine link (`https://claude.ai/code/routines/<trigger id>`, in the table), or turn the task off on the user's go with `RemoteTrigger` `update` `{"enabled": false}`.

When `list_triggers` or `get_session` is not available in this session, say so and name that part as not checked. Do not report "no dropped follow-ups" without the table.
