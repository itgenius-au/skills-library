# Search your vault (recall)

This is how you search your own vault for past sessions. It works once
logging is set up by the `session-vault-setup` skill.

## When to use this

- Someone asks "what did we do with X?" or "check the vault for Y".
- You need context from a past session, for example why a decision was made.
- You are checking when or how something broke or changed.
- You want to find which project a past conversation belongs to.
- You are rebuilding a work history, for example for a status update.

## What the vault does not hold

The vault logs Claude Code, Codex and VS Code sessions only. It does NOT hold
claude.ai web chats, claude.ai Projects threads, or claude.ai/code cloud sessions.
If a search finds nothing, check whether the work happened on claude.ai.

Search claude.ai from the user's own logged-in browser tab (the Claude in Chrome
javascript tool on a claude.ai page), so the request carries their session; never copy
or store the cookie. Repeat per organization and per account the user signs in with:

- Organizations: `GET /api/organizations`
- Web chats (Projects threads included): `GET /api/organizations/{org}/chat_conversations?limit=300`,
  then `GET /api/organizations/{org}/chat_conversations/{uuid}?tree=True&rendering_mode=messages`
- Code sessions: `GET /v1/sessions?limit=100` with headers `anthropic-version: 2023-06-01`,
  `x-organization-uuid: {org}`, `anthropic-beta: ccr-byoc-2025-07-29` (page with
  `after_id`); events at `GET /v1/sessions/{id}/events?limit=1000`. `environment_kind`
  is `anthropic_cloud` (runs at Anthropic, never on your disk) or `bridge` (Remote
  Control; the transcript is on the machine that ran it).

Match text inside the page script and return only ids, titles and hit counts, so
tokens or customer data in the transcripts do not come back into your context.

## Run queries with vault-query.sh

`scripts/vault-query.sh` is the sanctioned read-only path into your vault. It resolves your
project, dataset, and isolated service-account config from `~/.claude/session-vault-setup.config.json`
(or `SESSION_VAULT_CONFIG`), then runs one query as the vault service account. It accepts only a single read-only `SELECT` or
`WITH` statement (no `;`, no comments, no write or DDL verbs).

```
bash scripts/vault-query.sh "SELECT ... FROM messages WHERE ..."
bash scripts/vault-query.sh --format=json "SELECT ... FROM messages WHERE ..."
```

The script sets the default project and dataset for you, so you can write `FROM messages`
directly. You can also fully qualify the table as `` `PROJECT.DATASET.messages` `` if you
prefer, or need to query a different project.

There is no separate "search" command. Recall is just a `SELECT` against the `messages` table
(and `session_heartbeat` if you set `logging.heartbeat_enabled` via `session-vault-setup`), run through `vault-query.sh`.

## Table and column reference

The vault has one dataset (default `claude_memory_vault`) with a `messages` table and, only
when `logging.heartbeat_enabled` is true (set via `session-vault-setup`), a `session_heartbeat` table. There is no separate
deduplicated view: `messages` is the table to query. Full column list and types:
[bq-schema.md](bq-schema.md).

Columns you will use most for recall:

| Column | Meaning |
|---|---|
| `session_id` | groups rows into one conversation |
| `timestamp` | when the row was written |
| `role` | `user`, `assistant`, or `tool` |
| `content` | the message text |
| `tool_calls` / `tool_results` | stringified JSON, not native JSON |
| `project_dir` | the working directory the row came from |
| `model` | the assistant model id for that row |
| `client` | `terminal`, `vscode`, `cursor`, `windsurf`, or `codex` |
| `machine` | which computer wrote the row |

## Filter by project

`project_dir` holds the full working directory path. Filter with `LIKE '%slug%'` using a
short, distinctive part of your repo's directory name.

```sql
project_dir LIKE '%my-repo-name%'
```

**Parent-path caveat.** If you run a parent (orchestrator) repo that contains child repos as
subdirectories, the parent's directory name appears inside every child's path too. For
example, a parent at `/Users/you/Engineering/my-orchestrator/` and a child cloned at
`/Users/you/Engineering/my-orchestrator/some-child/` both match
`project_dir LIKE '%my-orchestrator%'`. To match only the parent, use an exact end match or an
exact path, not a loose `%...%` on both sides:

```sql
project_dir LIKE '%/my-orchestrator'          -- ends exactly there, no trailing slash
-- or
project_dir = '/Users/you/Engineering/my-orchestrator'
```

**Map your own repos.** Keep a short mental (or written, in your own notes, not in this
skill) map of short project names to the directory slug you actually cloned them under. One
example row:

| Short name you use | Directory slug to filter on | Example filter |
|---|---|---|
| "the API project" | `my-api-repo` | `project_dir LIKE '%my-api-repo%'` |

You do not need to edit this skill to add your own projects. Just use the slug that matches
your own checkout.

## Example queries

Run each of these through `bash scripts/vault-query.sh "<SQL>"`. Each one searches `content`,
`tool_calls`, and `tool_results` together, not just message text, and reports which column
matched in `matched_in`. They use `STRPOS`, not `LIKE`: in `LIKE`, `_` matches any character,
so `%tool_use_id%` also matches a `tool-use-id` tag.
The raw `messages` table can show one row twice (a hook copy and a bulk-sync copy). If your
setup defines a deduplicated view (for example `messages_deduped`), query that
instead; a standard vault has no separate view.

**Topic search, most common (90-day window)**

```sql
WITH q AS (SELECT LOWER('your search term') AS t),
hits AS (
  SELECT m.session_id, m.timestamp, m.role, m.project_dir,
    CONCAT(IFNULL(m.content, ''), ' ', IFNULL(m.tool_calls, ''), ' ', IFNULL(m.tool_results, '')) AS hay, q.t,
    CASE WHEN STRPOS(LOWER(IFNULL(m.content, '')), q.t) > 0 THEN 'content'
         WHEN STRPOS(LOWER(IFNULL(m.tool_calls, '')), q.t) > 0 THEN 'tool_calls'
         ELSE 'tool_results' END AS matched_in
  FROM messages m CROSS JOIN q
  WHERE m.timestamp >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 90 DAY)
    AND (STRPOS(LOWER(IFNULL(m.content, '')), q.t) > 0
      OR STRPOS(LOWER(IFNULL(m.tool_calls, '')), q.t) > 0
      OR STRPOS(LOWER(IFNULL(m.tool_results, '')), q.t) > 0))
SELECT session_id, timestamp, role, project_dir, matched_in,
  SUBSTR(hay, GREATEST(1, STRPOS(LOWER(hay), t) - 200), 500) AS snippet
FROM hits ORDER BY timestamp DESC LIMIT 20
```

This reads roughly 4.4x the bytes of a content-only search over the same window.
`tool_calls` / `tool_results` are stringified JSON, so newlines inside them show as `\n`,
and older rows may show non-ASCII text as `\uXXXX` escapes: search a plain ASCII fragment
for a term that has accents.

**Project-scoped topic search**

Same shape, with a `project_dir` filter in place of the time filter, so it reads your full
history (add the time filter back to cut scanned bytes):

```sql
WITH q AS (SELECT LOWER('your search term') AS t),
hits AS (
  SELECT m.session_id, m.timestamp, m.role, m.project_dir,
    CONCAT(IFNULL(m.content, ''), ' ', IFNULL(m.tool_calls, ''), ' ', IFNULL(m.tool_results, '')) AS hay, q.t,
    CASE WHEN STRPOS(LOWER(IFNULL(m.content, '')), q.t) > 0 THEN 'content'
         WHEN STRPOS(LOWER(IFNULL(m.tool_calls, '')), q.t) > 0 THEN 'tool_calls'
         ELSE 'tool_results' END AS matched_in
  FROM messages m CROSS JOIN q
  WHERE project_dir LIKE '%your-slug%'
    AND (STRPOS(LOWER(IFNULL(m.content, '')), q.t) > 0
      OR STRPOS(LOWER(IFNULL(m.tool_calls, '')), q.t) > 0
      OR STRPOS(LOWER(IFNULL(m.tool_results, '')), q.t) > 0))
SELECT session_id, timestamp, role, project_dir, matched_in,
  SUBSTR(hay, GREATEST(1, STRPOS(LOWER(hay), t) - 200), 500) AS snippet
FROM hits ORDER BY timestamp DESC LIMIT 20
```

**Recent window first, then widen**

Start with a short time window, and widen it (or drop the time filter, see the cross-project
example below) only if you find nothing:

```sql
WITH q AS (SELECT LOWER('your search term') AS t),
hits AS (
  SELECT m.session_id, m.timestamp, m.role, m.project_dir,
    CONCAT(IFNULL(m.content, ''), ' ', IFNULL(m.tool_calls, ''), ' ', IFNULL(m.tool_results, '')) AS hay, q.t,
    CASE WHEN STRPOS(LOWER(IFNULL(m.content, '')), q.t) > 0 THEN 'content'
         WHEN STRPOS(LOWER(IFNULL(m.tool_calls, '')), q.t) > 0 THEN 'tool_calls'
         ELSE 'tool_results' END AS matched_in
  FROM messages m CROSS JOIN q
  WHERE m.timestamp >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 7 DAY)
    AND (STRPOS(LOWER(IFNULL(m.content, '')), q.t) > 0
      OR STRPOS(LOWER(IFNULL(m.tool_calls, '')), q.t) > 0
      OR STRPOS(LOWER(IFNULL(m.tool_results, '')), q.t) > 0))
SELECT session_id, timestamp, role, project_dir, matched_in,
  SUBSTR(hay, GREATEST(1, STRPOS(LOWER(hay), t) - 200), 500) AS snippet
FROM hits ORDER BY timestamp DESC LIMIT 20
```

**What did <person> decide about X?**

Sub-agent prompts and task notifications are stored with `role = 'user'`. A plain role filter
therefore returns mostly agent text, not the person's own words. Filter on the role, a date
bound, a keyword and a short length, and drop the rows that agents write as user turns:

```sql
SELECT session_id, timestamp, SUBSTR(content, 1, 600) AS content
FROM messages
WHERE role = 'user'
  AND timestamp >= TIMESTAMP('2026-09-01')
  AND STRPOS(LOWER(content), 'your keyword') > 0
  AND LENGTH(content) < 1500
  AND NOT STARTS_WITH(content, 'You are')
  AND NOT STARTS_WITH(content, 'Today is')
  AND NOT STARTS_WITH(content, '<task-notification')
  AND NOT STARTS_WITH(content, 'Another Claude')
  AND NOT STARTS_WITH(content, 'Read-only')
  AND NOT STARTS_WITH(content, 'READ-ONLY')
ORDER BY timestamp DESC LIMIT 30
```

Run it with `bash scripts/vault-query.sh "<SQL>"`. The `LENGTH` cap removes pasted documents
and long generated briefs. Add a `project_dir` filter to scope it to one repo. A hit is the
person's instruction or decision. Read the session deep dive below for the context around it.
This recipe reads only `content`, so it costs about as much as a content-only search.

**Session deep dive, after you have a session_id**

```sql
SELECT timestamp, role, SUBSTR(content, 1, 1000) AS content
FROM messages
WHERE session_id = 'SESSION_ID'
ORDER BY timestamp ASC
```

**Recent sessions for a project**

```sql
SELECT session_id, MIN(timestamp) AS started, MAX(timestamp) AS ended,
       COUNT(*) AS rows, ANY_VALUE(model) AS model
FROM messages
WHERE project_dir LIKE '%your-slug%'
GROUP BY session_id
ORDER BY started DESC
LIMIT 20
```

**Cross-project search, no time filter**

No time filter reaches your full history, at roughly 4.6x the bytes of a content-only search
over the same range:

```sql
WITH q AS (SELECT LOWER('your search term') AS t),
hits AS (
  SELECT m.session_id, m.timestamp, m.role, m.project_dir,
    CONCAT(IFNULL(m.content, ''), ' ', IFNULL(m.tool_calls, ''), ' ', IFNULL(m.tool_results, '')) AS hay, q.t,
    CASE WHEN STRPOS(LOWER(IFNULL(m.content, '')), q.t) > 0 THEN 'content'
         WHEN STRPOS(LOWER(IFNULL(m.tool_calls, '')), q.t) > 0 THEN 'tool_calls'
         ELSE 'tool_results' END AS matched_in
  FROM messages m CROSS JOIN q
  WHERE (STRPOS(LOWER(IFNULL(m.content, '')), q.t) > 0
      OR STRPOS(LOWER(IFNULL(m.tool_calls, '')), q.t) > 0
      OR STRPOS(LOWER(IFNULL(m.tool_results, '')), q.t) > 0))
SELECT session_id, project_dir, timestamp, role, matched_in,
  SUBSTR(hay, GREATEST(1, STRPOS(LOWER(hay), t) - 200), 500) AS snippet
FROM hits ORDER BY timestamp DESC LIMIT 20
```

**Codex-only search**

```sql
WITH q AS (SELECT LOWER('your search term') AS t),
hits AS (
  SELECT m.session_id, m.timestamp, m.role, m.project_dir,
    CONCAT(IFNULL(m.content, ''), ' ', IFNULL(m.tool_calls, ''), ' ', IFNULL(m.tool_results, '')) AS hay, q.t,
    CASE WHEN STRPOS(LOWER(IFNULL(m.content, '')), q.t) > 0 THEN 'content'
         WHEN STRPOS(LOWER(IFNULL(m.tool_calls, '')), q.t) > 0 THEN 'tool_calls'
         ELSE 'tool_results' END AS matched_in
  FROM messages m CROSS JOIN q
  WHERE client = 'codex'
    AND (STRPOS(LOWER(IFNULL(m.content, '')), q.t) > 0
      OR STRPOS(LOWER(IFNULL(m.tool_calls, '')), q.t) > 0
      OR STRPOS(LOWER(IFNULL(m.tool_results, '')), q.t) > 0))
SELECT session_id, project_dir, timestamp, role, matched_in,
  SUBSTR(hay, GREATEST(1, STRPOS(LOWER(hay), t) - 200), 500) AS snippet
FROM hits ORDER BY timestamp DESC LIMIT 20
```

More recipes (recent sessions, activity by machine, token usage): [queries.md](queries.md).

## Workflow

1. Pick the directory slug for the project in question, using the parent-path caveat above.
2. Start with a 7-day window. Widen to 30 days, or drop the time filter, if you find nothing.
3. Run the query with `bash scripts/vault-query.sh`.
4. Read the results and pull out the key facts, decisions, or context.
5. If you need more detail, take the `session_id` from a result row and run the session
   deep-dive query above.

## Result-handling tips

- `role = 'user'` is the person's own messages plus agent-written turns (sub-agent prompts, task notifications). See "What did <person> decide about X?" to filter them out; `role = 'assistant'` is Claude's replies.
- `tool_calls` and `tool_results` are stringified JSON in a STRING column, not native JSON.
  Parse them client-side if you need structured fields out of them.
- Keep `SUBSTR(content, 1, 500)` for a first pass. Raise it to 1000 or more only for a
  session deep dive, so you do not pull huge result sets by accident.
- The `machine` column tells you which computer wrote the row, useful when someone works
  across more than one machine.
- **Recover a file a past session wrote.** A script a session kept only in a temporary scratchpad
  may be gone with that machine, but its `Write` call is in the vault. Select `tool_calls` for that
  `session_id` where `STRPOS(tool_calls, '<file name>') > 0`, parse the JSON client-side, and
  take `input.content` of the `Write` call, then apply any later `Edit` calls in order. Read the
  session's `tool_results` for the same window to see how it was used.
- **Duplicate rows are possible.** Two writers feed the `messages` table: the real-time hook
  and the daily bulk sync. A row can land twice if both write it. If a count looks doubled,
  deduplicate by `uuid` in your query, for example with
  `QUALIFY ROW_NUMBER() OVER (PARTITION BY uuid ORDER BY timestamp) = 1`, or use
  `SELECT DISTINCT`.
- **Very recent sessions may be missing.** If the hooks lagged, or logging was only just
  turned on, the last few minutes may not be in BigQuery yet. Check your local transcripts as
  a fallback: Claude Code sessions under `~/.claude/projects/`, Codex sessions under
  `~/.codex/sessions/`. Codex rows only land in BigQuery after the daily sync runs, since
  Codex has no live hook. Local transcript retention is set by `cleanupPeriodDays` in
  `~/.claude/settings.json`. The default is about 30 days. When a raised value is set (for
  example 1000), a missing transcript is not retention rolloff.
- Run a rough `COUNT(DISTINCT session_id)` first if you are not sure how much data a filter
  will return, before pulling full content.
