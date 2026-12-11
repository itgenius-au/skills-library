---
name: google-chat-update
description: "Post a Google Chat message consistently, under the right identity: as yourself (admin DWD users only) when the user asked for the post, as your bot when the agent posts on its own or you have no DWD. Use this skill BEFORE any Chat post you are asked to send, draft-and-send, or reply on someone's behalf, in any space. A team-wide announcement of a skill, plugin or process change uses its announcement template. The identities come from a small config file, so it runs on any teammate's machine: bot writes via a Chat app service account, reads and self-writes via an admin service account with domain-wide delegation. Triggers on: post to chat, chat update, post as the bot, chat post, message a space, reply in chat thread, send this to chat, post that reply, send the message, chime in on chat, gchat reply, google chat update, announce to the team, team announcement."
---

# Google Chat Update: the Google Chat write layer

> **First run: run the setup check.** `python3 scripts/chat-post.py doctor` once per machine prints which commands work and the fix beside each failure. Exit 0 = every row OK, 1 = a row is not OK (a bot-only setup always exits 1 for commands it does not use), 2 = the config is missing, invalid, or still holds template values.

Post Google Chat messages from a session under the **right identity** ("Write identities: bot, self, user"). Identity, secret names, and GCP project come from your config file, so the same skill runs for anyone. "The user" means the person this agent works for.

## Setup

**Prerequisites (once per machine):**

- Python 3.9 or later with `google-auth` and `requests` (`python3 -m pip install --user google-auth requests`; Debian/Ubuntu: add `--break-system-packages`). A bot that borrows its account (`bot_sa_impersonate`) can post with `gcloud` alone.
- The `gcloud` CLI, signed in as an account with `secretmanager.versions.access` on the GCP project that holds your service-account keys. The helper reads each key from Google Secret Manager at run time and never writes it to disk.
- **For bot posts** (`post` / `reply` / `edit` with `--identity bot`): a Google Chat app with its own service account (via `bot_sa_secret`, or borrowed via `bot_sa_impersonate`). The bot must be a member of each space it posts in. Scope: `https://www.googleapis.com/auth/chat.bot`.
- **For user OAuth** (`--identity user`): a Secret Manager secret (`user_oauth_secret`) holding a user OAuth `{client_id, client_secret, refresh_token}` consented for the scopes you use.
- **For admin DWD reads and self/move writes** (`list`, `search`, `find`, `members`, `whois`, `read-thread`, `who-reacted`, `--identity self`, `react`, `react-opener`, `delete`, `move-into-thread`): a service account with **domain-wide delegation** (DWD), granted by a Google Workspace super admin in the Admin console (Security -> API controls -> Domain-wide delegation).

**Config file.** Copy `templates/google-chat-update.config.example.json` to `~/.claude/google-chat-update.config.json` (or set `GOOGLE_CHAT_UPDATE_CONFIG` to another path) and fill in your values. Delete keys you do not use. A value holding a template placeholder counts as unset.

| Key | Meaning |
|---|---|
| `gcp_project` | Secret Manager project holding your key secrets (optional if per-secret `*_project` overrides are set) |
| `bot_sa_secret` | Secret name of the bot's service-account key |
| `bot_sa_project` | Optional: project for `bot_sa_secret` when it differs from `gcp_project` |
| `bot_sa_impersonate` | Optional: borrow this bot service account via IAM Credentials (`generateAccessToken`), no key secret needed |
| `bot_display_name` | Expected sender display name on a bot post |
| `bot_user_id` | The bot's `users/<id>` (preferred for sender checks: never changes) |
| `admin_sa_secret` | Secret name of the DWD service-account key |
| `admin_sa_project` | Optional: project for `admin_sa_secret` |
| `move_sa_secret`, `move_sa_project` | Optional: DWD secret (and project) for `move-into-thread` when re-posting/deleting as authors (else `admin_sa_secret`) |
| `dwd_subject` | Email the DWD service account impersonates (usually yours) |
| `self_user_id` | Your own Chat `users/<id>` (sender check on self/user posts and own-emoji checks) |
| `default_write_identity` | `bot`, `self`, or `user` (default `bot`) |
| `default_read_identity` | Optional: `admin` or `user` (defaults to `user` if `user_oauth_secret` is set without `admin_sa_secret`, else `admin`) |
| `user_oauth_secret`, `user_oauth_project` | Optional: Secret Manager secret (and project) for `--identity user` |
| `operator_user_id` | Optional: human operator's `users/<id>` for automatic cc replies on agent-started threads |
| `gcloud_account` | Optional: pins the gcloud account reading secrets / impersonating |
| `react_emoji`, `personal_oauth_secret`, `personal_token_source`, `react_token_source` | Optional react emoji (default 👁) and react token settings |
| `agent_user_ids` | Optional list of `users/<id>` treated as agent accounts under `--identity user` for `--audience` checks |
| `internal_domains` | Optional list of email domains treated as internal by `--audience` (e.g. `["example.com"]`) |
| `write_defaults` | Optional object; `{"post_mode": "draft-first"}` holds every live write until `--approved` is passed after user review |

All command scopes, split-project rules, second-account reading, graceful degrade, and bot-not-in-space recovery live in [`references/setup-and-auth.md`](references/setup-and-auth.md).

## Post or draft

Ask first: who can read this space? The check is read-only (needs admin DWD):

```bash
python3 scripts/chat-post.py post spaces/SPACE_ID --audience     # every member of the space, by domain
python3 scripts/chat-post.py reply spaces/SPACE_ID/threads/THREAD_ID --audience   # the same, plus resolved-thread warnings
python3 scripts/chat-post.py post spaces/SPACE_ID --text-file /tmp/post.txt --identity bot --internal-no-go   # post with no-go guard
```

`--audience` labels each member by email domain (`internal_domains` in config). Exit 0 prints `Audience: internal (N)`. Exit 3 prints `EXTERNAL: <count> (<domains>)` for an outside person, an unexpanded group (it may hold outsiders), an unresolvable member, an unknown/empty domain list, or any failed read. Bots are counted, not checked. It also prints the identity: `agent (bot)`, or `agent (user ...)` only when the token comes from `user_oauth_secret` (not `personal_oauth_secret`) and `self_user_id` is listed in `agent_user_ids`; every other case, including `--identity self` and a person's own `--identity user`, prints `Identity: PERSON`. Exit 4 means an internal audience under a person identity.

- **Internal audience and an agent identity (exit 0):** can post and report without pausing for approval when configured for autonomous internal agent posts. The only no-go path is `--internal-no-go` on `post` or `reply`: the same command runs the check on the same space and identity and stops without posting unless it exits 0.
- **Anything else needs the draft first:** exit 3 or 4 (exit 3 also when admin DWD is missing), a post as the person (`--identity self`), a `draft` request ("draft", "let me see it first"), and any client-facing post. Show the exact text, the target (space and thread), and the sending identity, then wait for an explicit "yes" / "go". When the user already explicitly instructed you to send a specific post and did not ask for a draft, that instruction is the go.
- **Always a go, whatever the audience:** a company-wide or organization-wide post, and anything about a person's pay, performance, leave, exit or health.
- **Draft-first config gate:** with `"write_defaults": {"post_mode": "draft-first"}` in your config, `post`, `reply`, and live `edit`, `delete`, and `move-into-thread` (`--yes`) exit without writing until you pass `--approved` after the user reviews that exact write and confirms. Never add `--approved` on your own.

## Write identities: bot, self, user

Your default comes from `default_write_identity`; a post with no `--identity` flag goes as that identity.

| Who | Default | Why |
|---|---|---|
| A user WITH admin DWD on their own machine | `self` | Posts they ask for read as them; Chat adds a "via <app>" label |
| An unattended host (VM, poller) | `bot` | Nobody asked in real time, so the bot is the visible author |
| A teammate WITHOUT DWD | `bot` | The bot is their only write path |
| An agent with its own Workspace account | `user` | Posts read as the agent's own account; the token can post only as that account |

Pick by intent, overriding the default when it does not match:

- **The user asked for this post** and you have admin DWD: `--identity self`. It posts via DWD impersonating `dwd_subject` (scope `chat.messages.create`) and checks `sender.name == self_user_id`. An explicit instruction to send is the go to post as the user; do not separately ask "shall I post this as you?".
- **The agent is posting on its own** (pollers, triage, scheduled runs, recaps, follow-ups not asked for here): `--identity bot`, even when your default is `self`, so readers can tell automation from the person.
- **An agent account with its own user OAuth** (`user_oauth_secret`): `--identity user`. The agent posts as itself, never as a human; verify `sender.name == self_user_id`; tag the operator when configured ("Tag the human operator").
- **Self is the only way in** (a DM the bot cannot reach, a freshly created space the bot is not in): `--identity self`, with admin DWD.
- **No admin DWD:** bot, or `--identity user` if configured.

Always use this skill before posting. Never shortcut to raw `gws chat ...` or `gcloud ... print-access-token`: those post as the wrong identity. Keep `bot_display_name` equal to your Chat API App name. Existing apps keep Chat syntax (`*bold*`); newer apps may default to Markdown; `markup_syntax` can be set per message where needed.

## When to use this skill

- Sending, drafting-and-sending, or replying in a Chat thread on the user's behalf; closing-note summaries; cross-posting alerts or status into a space the bot is in.
- A DM, only where Workflow step 1 "Group room before DM" allows one.
- An agent posting updates on its own work ("Agent posts").

## Workflow

1. **Resolve the target.** Accept a space name, space ID, or message URL. `https://chat.google.com/room/<SPACE_ID>/<MSG_ID>?cls=N`: the second segment is the thread key. A three-segment link `.../room/<SPACE_ID>/<THREAD_ID>/<MSG_ID>` points at one message: read its thread first with `chat-post.py read-thread spaces/<SPACE_ID>/threads/<THREAD_ID> --full` before running any custom script.
   A group chat or DM has an empty `displayName`: run `chat-post.py find` and pick it by its latest messages. Otherwise match a named room against the full paginated space list ([`references/lessons.md`](references/lessons.md)). With multiple matches, show the matches and name your choice in the draft; never silently take the first.
   **Group room before DM.** A message to a teammate about shared work goes in the group room for that work, not a DM. Use a DM only when the person asks for one, the topic is private to that person (pay, performance, leave, health, an exit), or no group room for the work includes them. When unsure if the person is in the room, run `chat-post.py members <space>` and say in the draft who will see it; `@mention` them where appropriate. If an outside partner has multiple rooms across distinct entities or contexts, list the matching spaces and pick the one whose name matches the topic.
2. **Find the thread (only when replying).** `chat-post.py list` fetches the newest messages of the whole space: search for the text and capture `thread.name`. If you cannot find it, ask for the message link rather than guessing (with no admin DWD, skip `list` and ask). `list` cannot read an older thread or prove one is quiet: use `read-thread <thread> --full`, or `list <space> --since D [--until D]` to read a period. Before stating what someone has or has not been asked, or replying in a thread, read the whole thread with `read-thread <thread> --full`: an earlier answer may already be there.
   **Before any NEW top-level post about a customer, domain, person or topic, search for an existing thread:** `chat-post.py search <space> <domain>` (add `--term`, `--since`; it pages the full history, which `list --limit 100` plus grep misses). A match means reply in that thread **only when its newest message is 30 days old or less** (**7 days or less in a busy space** where `list --limit 100` reaches back less than 30 days). Never reply in an older thread, whoever posts: this overrides every "reply in the existing thread" rule. Start a new thread (short opener, then body as first reply, step 5) and link to the old thread in that reply. Read the newest message date with `read-thread` first (with no admin DWD, ask for the date; an unknown age is treated as stale). Put the `SEARCHED ...` line in the draft; `SEARCHED 0 messages` is not a clean result (check space name and access). Read the opener of each `THREAD` line before calling the result "none".
   **An unthreaded space has no threads** (every `list` message has its own `thread=`): a `reply` posts into the main flow with a NEW thread name. Tag the person (`<users/USER_ID>`) so readers see who it answers.
3. **Resolved-thread warning.** `reply` (and `reply --audience`) prints a `WARNING` when the newest message reads like a close or the thread has been quiet over 24 hours. It never blocks. For a resolved thread, the default is a closing note for the record, not a fresh question. Re-read the thread before finalizing the text.
4. **Draft, then post.** Apply "Post or draft" above. For a team-wide announcement of a skill, plugin or process change, read [`references/announcement-template.md`](references/announcement-template.md) before writing the draft. When a draft is needed, show the exact text and resolved target as a Markdown quote (`>` before each line), not a fenced block (keep fenced blocks only for copy-paste text). Markdown joins consecutive quote lines: put a line holding only `>` where the post has a blank line, and end each line before a non-blank line with `\`. Use `--dry-run` to inspect the exact JSON payload.
   **Name the sending identity in the draft, and check it first.** Before saying a post goes as the bot, confirm the bot is in the space (`chat-post.py members <space>`). If not, the bot post fails with 403 (`references/setup-and-auth.md`): say in the draft it will go as the user, or ask a human to add the bot.
5. **Post.** Use `chat-post.py post` or `reply` (add `--identity self` when posting as the user). Verify the sender in the response matches the identity intended. When reporting, link the space and thread using the `URL:` line the helper prints (`read-thread` prints one too without `--json`; or build `https://chat.google.com/room/<SPACE_ID>/<THREAD_ID>`).

   **Every new top-level thread: a short opener, then the body as the first reply.** Post a short title of a few words as the new message (it becomes the thread title in the space list). The opener carries no `@mentions`: put every `<users/ID>` in the first reply or later. The opener is at most 3 non-empty lines; an attachment may go with it. Then post the detail with `reply`. (When the helper posts the operator cc, that cc is the first reply and your detail is the next.) Never post the whole detail as the first message, and never fake a title with an all-bold first line on top of body text. A reply to an existing thread keeps its normal shape; a genuine single message or DM stays one message.
   **`post` enforces the shape in code:** it exits 2 (before any network call, also under `--dry-run`) for more than 3 non-empty lines, over 300 characters, an `@mention`, or an all-bold first line followed by more text. `reply` is never limited. For a genuine single message (a DM or one-off notice) pass `--allow-long-post "<reason>"` (required, printed). To fix a long post already live, `edit` it down to the opener (preview first, `--yes` on the user's go, your own messages only; pass `--identity bot` or `--identity user` for posts made by those accounts), then `reply` with the detail.

## Helper script

The helper is `scripts/chat-post.py` (run `bash scripts/tests/run-tests.sh` to verify offline with `pytest`). It picks credentials from config; you pass no secrets on the command line.

```bash
# Setup check (exit 0 = all OK, 1 = partial/fail rows, 2 = config unusable)
python3 scripts/chat-post.py doctor

# List recent messages (admin DWD; --full prints whole messages instead of 200 chars)
python3 scripts/chat-post.py list spaces/SPACE_ID --limit 30

# Read a time window of the whole space, oldest first (--until DATE is inclusive; up to 50 pages)
python3 scripts/chat-post.py list spaces/SPACE_ID --since 2026-11-10 --until 2026-11-16 --full

# Search full space history before starting a NEW top-level post (default 180 days; any --term matches)
python3 scripts/chat-post.py search spaces/SPACE_ID example.com --term "Example Pty" --since 2026-08-01

# Threaded reply and top-level new thread as the bot
python3 scripts/chat-post.py reply spaces/SPACE_ID/threads/THREAD_ID "your text here" --identity bot
python3 scripts/chat-post.py post spaces/SPACE_ID "Short thread title" --identity bot

# Post AS YOURSELF (user asked for it; needs admin DWD)
python3 scripts/chat-post.py post spaces/XXXX "Short thread title" --identity self
python3 scripts/chat-post.py reply spaces/XXXX/threads/YYYY "caption" --identity self --attach /tmp/shot.png

# Post as an agent's own account (user OAuth, no DWD); helper posts operator cc if configured
python3 scripts/chat-post.py post spaces/XXXX --text-file /tmp/post.txt --identity user
# Agent's first reply in a thread someone else started: tag the operator too
python3 scripts/chat-post.py reply spaces/XXXX/threads/YYYY --text-file /tmp/post.txt --identity user --tag-operator

# Multi-line text: use --text-file (or - for stdin). Dry-run previews the JSON payload.
python3 scripts/chat-post.py reply spaces/XXXX/threads/YYYY --text-file /tmp/post.txt --dry-run
python3 scripts/chat-post.py reply spaces/XXXX/threads/YYYY --text-file /tmp/post.txt

# Find a space with no name (group chat or DM): recently active spaces with latest messages (admin DWD)
python3 scripts/chat-post.py find --days 3 --per 3 --top 20

# Who can read a space: people, bots, invited members, groups (not expanded); --emails adds emails
python3 scripts/chat-post.py members spaces/SPACE_ID --emails

# Read ONE whole thread, oldest first, up to 20 pages, with attachments and reactions (--json prints raw messages)
python3 scripts/chat-post.py read-thread spaces/SPACE_ID/threads/THREAD --full [--json]

# Who reacted to a message, and resolve Chat user ids -> email, full name, org unit, suspended flag
python3 scripts/chat-post.py who-reacted spaces/SPACE_ID/messages/THREAD.MSG
python3 scripts/chat-post.py whois users/111111111111 users/222222222222

# A genuine single-message post that is not a short opener
python3 scripts/chat-post.py post spaces/SPACE_ID --text-file /tmp/post.txt --allow-long-post "direct message"
```

**Text with backticks, `<users/..>`, quotes or `$` goes through `--text-file`, never an inline string. Identify senders by id or email (`whois`), not by display name.**

Details on `whois`, exit codes 3 and 4, and non-zero exits: [`references/helper-details.md`](references/helper-details.md).
Command lines and details for `react`, `react-opener`, `unreact-opener`, `delete`, `edit`, and `move-into-thread`: [`references/other-commands.md`](references/other-commands.md) and [`references/moves-and-reactions.md`](references/moves-and-reactions.md).

## Mentions

Plain `@Name` is just text. Tag with `<users/USER_ID>` (find the id with `members <space> --emails` or `whois`), keep mentions out of the opener, and verify the posted message's `annotations` array contains `USER_MENTION`. Directory lookup and edge cases: [`references/mentions.md`](references/mentions.md).

## Message formatting

Chat bold is `*single asterisks*`, italics `_underscores_`, code in backticks (not standard Markdown): convert drafts and check with `--dry-run`. Link named items inline where Chat supports it (`<https://url|name>` or plain URL, keeping agent-post openers free of links so the link lives in the first reply). A skill, plugin, or process announcement uses [`references/announcement-template.md`](references/announcement-template.md). A post drafted in a person's name states only what is done and running, promises no future follow-up, and avoids tagging people purely to track a reminder.

## Agent posts

Standard pattern for unattended or autonomous agent posts:

1. **Room.** Post routine agent updates to the configured agent updates room, not a general team discussion room.
2. **Sender.** Use the agent's own identity (bot, Chat app, named webhook, or dedicated `--identity user` account). Never post routine automation as a human.
3. **One thread per work item.** The first post about an item opens a thread; every subsequent stage (plan, progress, blocked, done) is a reply. Start a new thread only for a new item, a thread older than the Workflow step 2 age limit, or a standalone status alert (one line).
4. **Opener: the item's title, with no link and no `@mentions`.** If `operator_user_id` is configured, the operator cc is posted as the first reply ("Tag the human operator"). Put the stage, session/task links, and details in thread replies (Workflow step 5). Strip email addresses, card numbers, and bank details from titles before posting.
5. **Announcements** of a new skill, tool, or process link to their help/setup guide in a reply.
6. **Content.** Keep posts concise and appropriately scoped to the room's audience.

## Verification (and the duplicate-post trap)

A non-zero exit or formatter error is not proof the message failed: the API call may have landed. Before any retry, check: for a reply, run `read-thread <thread> --full` (`list` shows only the newest messages of the whole space and can miss it); for a new thread or an unthreaded-space reply, run `list <space> --limit 5` and raise `--limit` until it reaches past your post time. If it landed, do not retry.

## Tag the human operator

When `operator_user_id` is configured, a bot or user `post` sends the opener clean and then posts `cc <users/OP>` as the first reply so the operator gets notifications. Flags, exit 4 recovery, and suppression rules: [`references/operator-tag.md`](references/operator-tag.md).

## Guardrails

- An internal-only post needs `--audience` (a listed room name is not proof a room is internal).
- This skill is for proactive posts you decided to send, not auto-replies to chat events.
- Approval does not carry forward indefinitely: re-confirm if more than 60 minutes pass between approval and send.
- Never re-run `post` after exit 4: the opener is already live and only the operator cc failed ([`references/operator-tag.md`](references/operator-tag.md)).
- Never write `@Display Name` to tag someone ([`references/mentions.md`](references/mentions.md)).
- Replying to a thread you cannot find: ask for the message link rather than posting a top-level message.

## Common mistakes

| Mistake | Result | Fix |
|---|---|---|
| `gcloud auth application-default print-access-token` to post | Posts as the operator, not the bot | Use `bot_sa_secret` / `bot_sa_impersonate` via the helper |
| Omitting `messageReplyOption=REPLY_MESSAGE_OR_FAIL` on replies | Wrong or missing thread silently creates a new top-level message | Use `chat-post.py reply` (always sets it) |
| Posting into a resolved or stale thread | Noisy, missed, or out-of-context | Run the 30d/7d age check + resolved-thread check first |
| Skipping the approval gate | Unreviewed comms posted | Show draft + target + identity and wait for explicit go |
| Posting automation with a `self` default | Reads as the human user | Pass `--identity bot` for anything the user did not ask for |
| Checking history with `list --limit 100` + grep | Misses older threads and duplicates topics | Use `chat-post.py search <space> <topic>` and cite its `SEARCHED` line |
| Posting a new thread as one long message or bold fake-title | Space thread list shows a wall of text | Short opener (`<=3` lines, no `@mentions`), then body via `reply` |

## Red flags: STOP

- About to call `print-access-token` or another Chat CLI to post -> wrong identity; use the helper
- About to post without showing the exact text first -> missing approval gate (unless explicitly instructed to send, or `--internal-no-go` passes for an internal agent post)
- Thread's newest message is older than 30 days (7 days in a busy space) or thread reads resolved -> start a new thread linking the old one, or confirm closing note
- Replying to a thread you cannot find -> ask for the message link
- Approval older than 60 minutes -> re-confirm
- About to write `@Display Name` -> plain text, will not ping; use `<users/USER_ID>`

For posting a PR review update to a code owner in Chat (format and browser fallback), see [`references/review-thread-post.md`](references/review-thread-post.md).
For API quirks and edge cases (member reads, `--identity user` line breaks, attachment download, message deletes/edits, Apps Script triggers), see [`references/lessons.md`](references/lessons.md).
