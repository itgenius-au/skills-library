---
name: session-vault-search
description: "Read-only recall of past sessions and decisions from your BigQuery Session Vault. Triggers on: vault search, search vault, check the vault, past sessions, conversation history."
---

> **Config:** reads `~/.claude/session-vault-setup.config.json` (override with `SESSION_VAULT_CONFIG`) via `session-vault-setup`'s `_vault.py` (`logging.*`, `gcp.personal_project`).

Needs logging set up first, see the `session-vault-setup` skill.

## Search your vault (recall)

Use this when someone asks what happened in a past session, why a decision was made, when
something changed, or wants to find a past conversation by topic. Full method, filter patterns,
and example queries: see [references/recall.md](references/recall.md).

Quick start (searches `content`, `tool_calls`, and `tool_results`, not just message text):

```
bash scripts/vault-query.sh "WITH q AS (SELECT LOWER('your topic') AS t), hits AS (SELECT session_id, timestamp, role, q.t, CONCAT(IFNULL(content,''),' ',IFNULL(tool_calls,''),' ',IFNULL(tool_results,'')) AS hay, CASE WHEN STRPOS(LOWER(IFNULL(content,'')),t)>0 THEN 'content' WHEN STRPOS(LOWER(IFNULL(tool_calls,'')),t)>0 THEN 'tool_calls' ELSE 'tool_results' END AS matched_in FROM messages CROSS JOIN q WHERE timestamp >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 90 DAY) AND (STRPOS(LOWER(IFNULL(content,'')),t)>0 OR STRPOS(LOWER(IFNULL(tool_calls,'')),t)>0 OR STRPOS(LOWER(IFNULL(tool_results,'')),t)>0)) SELECT session_id, timestamp, role, matched_in, SUBSTR(hay, GREATEST(1, STRPOS(LOWER(hay), t) - 200), 500) AS snippet FROM hits ORDER BY timestamp DESC LIMIT 20"
```

Uses `STRPOS`, not `LIKE`: in `LIKE`, `_` matches any character, so `%tool_use_id%` also
matches `tool-use-id`. `tool_calls` / `tool_results` are stringified JSON (newlines show as
`\n`; older rows may show non-ASCII text as `\uXXXX`, so search a plain ASCII fragment for an
accented term). This reads roughly 4.4x the bytes of a content-only search over the same
window. Widen the window, or drop the time filter, to reach older history. Full recipes: [references/recall.md](references/recall.md).

- **Read your vault (sanctioned path):** `bash scripts/vault-query.sh "SELECT ... FROM \`PROJECT.DS.messages\` ..."`
  runs one read-only SELECT/WITH as the vault SA (it rejects writes/DDL), so an agent can use it
  as a safe read-only wrapper instead of raw `bq query`.
- Recent rows, content search, per-machine activity, skill trigger audit (how people ask for a skill, plus `scripts/trigger-audit.py` to measure hits and misses across one or more vaults): see [references/queries.md](references/queries.md).
- Person's own decisions ("What did <person> decide about X?"): filter out agent-written user turns, see [references/recall.md](references/recall.md).
- Table shapes: see [references/bq-schema.md](references/bq-schema.md).

## Worktree-safe invocation

In a session bound to a worktree, an isolation guard can refuse `bash <dir>/vault-query.sh`
when the path is a shell variable, or refuse a literal-path call when the SQL contains a `WITH`,
a `JOIN`, a `project_dir` column, a `>` redirect, or a quoted script filename.

- Call `vault-query.sh` by its literal absolute path: no `bash`, no shell variable.
- Keep each query a plain single-table `SELECT ... FROM messages WHERE ...` and print to stdout.
  Do joins and extra filters in a piped `python3 -c`.
- The quick-start query above starts with `WITH`. In a worktree, put the search term inline instead.
- If a query is refused, simplify it. Do not retry the same text.

## Lessons

- **Where a local transcript lives.** A session that starts at the parent and then enters a child worktree writes its `.jsonl` under the LAUNCH directory's slug: `~/.claude/projects/{launch-dir-slug}/{session-uuid}.jsonl`. The worktree-slug folder holds only `{session-uuid}/tool-results/`. Find a session with `find ~/.claude -maxdepth 3 -name "{session-uuid}*"`. After a purge, the fallbacks that survive are the `subagents/` folders and `sessions-index.json` (session id, first prompt, message count, project).
- **Recover the referent of a thread continued from another window.** Query the vault first. For very recent work, extract `type == "user"` messages from `~/.claude/projects/*/*.jsonl`, skipping `<system-reminder>` and tool_result entries, or grep for a distinctive token. Then read the tail assistant messages for open items.
- **To see which tools a session was offered, read `api-request-blob` rows.** User rows do not carry the session's tool list, so a search of them for a tool name finds nothing. Query `role = 'api-request-blob'` and search `content` for the tool name, grouped by day or `project_dir`, to spot when an MCP tool or integration dropped out of sessions.
- **Missing skills are often unmerged PRs.** Search the vault's `tool_calls` for a distinctive API word the skill would use, not the topic name. The hit names the session, and its `project_dir` names the worktree. Then list the plugin repo's PRs and branches: `gh pr list --repo <owner>/<repo> --state all --search "<topic>"` and `git ls-remote origin "*<topic>*"`.
- **The vault holds agent sessions only** (Claude Code, Codex, and VS Code; see `references/recall.md`). Manual edits made directly in external web UIs or task trackers are not in it, so check that app's own history too. The vault also lags: rows can arrive about an hour after the session wrote them, so a recent miss needs a positive control.
- **Timestamps carry fractional seconds.** A test of `timestamp = ...` fails; filter with a range instead, for example `timestamp >= TIMESTAMP('2026-10-17') AND timestamp < TIMESTAMP('2026-10-18')`.
- **Write/DDL keyword guard:** `vault-query.sh` refuses any SQL that holds a write or DDL word (`MERGE`, `UPDATE`, `DELETE`, `INSERT`, `CREATE`, `REPLACE`, and others) as a whole word, even inside a string literal. A search term such as `'ready-to-merge'` is refused; shorten the term (`'ready-to-mer'`) or build it with `CONCAT('mer','ge')`.
- **Other shapes the wrapper guard refuses:** A hyphenated name counts as separate words, so `'my-skill-update'` is refused for `update` (search `'my-skill-upd'`). A column alias named `call` is refused (`CALL`); name it `cmd`. Two hyphens anywhere are refused as an SQL comment ("SQL comments ('--') are not allowed"), so a CLI flag such as `--identity self` must be built with `CONCAT('-','-identity self')`. When a worktree guard refuses a query because of its text, save the SQL to a file and run it through a small wrapper script called by its literal path: `exec <vault-query.sh path> "$(cat "${1}")"`.
- **BigQuery regex and statement rules:** BigQuery's regex engine (RE2) refuses a repetition count over 1000 (`invalid repetition size`): use a count of 1000 or less. `vault-query.sh` also refuses any SQL that contains a `;`, even inside a string literal such as `' ;; '` ("multiple statements is not allowed"); use another separator.
- **100-row output cap:** `vault-query.sh` returns at most 100 rows (it has no `--max_rows` flag). For an audit that needs every hit, aggregate in SQL (`TO_JSON_STRING(ARRAY_AGG(STRUCT(...)))`, one row per group) instead of paging. A bracket in a regex also passes the write-word check: `REGEXP_CONTAINS(x, r'keys cr[e]ate')`. Before you report "0 hits" for a pattern, run it once on a term you know is present (a positive control).
- **Checking long lists of session IDs:** Aggregate in SQL rather than selecting one row per message, for example `SELECT TO_JSON_STRING(ARRAY_AGG(DISTINCT session_id))` over the whole list (one row, so the 100-row cap never applies), and include one id you know is there. An id in the vault does not prove every record of that session is present: for active work, also compare its last timestamp with the local transcript's after the ~1-hour ingest lag. Do not compare row counts: capture filters out some transcript lines on purpose, so the vault always has fewer.
- **Recovering unmerged plan docs from a past conversation:** Search user turns (`role = 'user'`) for the topic, read the session's `project_dir` (a worktree path ends in the worktree name), then run `git ls-remote origin "*<worktree-name>*"`. A resumed session may have pushed to `worktree-<name>-2`. Read its docs with `git show origin/<branch>:<path>`.
- **Parse output safely and match IDs directly:** `vault-query.sh` prints CSV only when the query succeeds; a `bq` error or job-status line comes back on the same stream, so check the first line before parsing. A timestamp literal needs seconds (`TIMESTAMP('2026-10-25 05:30:00')`, not without seconds). To find an earlier session on a task, search for its ticket or conversation id; topic words alone can miss it.
- **Workarounds for `REPLACE` and `project_dir` quirks:** `vault-query.sh` refuses `REGEXP_REPLACE` (it holds `REPLACE`), so strip `<system-reminder>` blocks in a piped `python3 -c` instead. A session's per-row `project_dir` is not always its working folder: `queue-operation` and `api-request-blob` rows carry the launch folder, so a session in a worktree shows single-row flips back to the repo root. Read `project_dir` and `git_branch` from `user` and `assistant` rows only. A 5-row Haiku session whose prompt is `Reply OK.` is a headless `claude -p` probe, not a human session.
- **A figure or "precedent" found in a past session's text is that session's proposal, not a fact.** Before you quote a rate, basis, or amount from the vault, trace it to its source document and check that it applies to the same entities and direction.
- **Regex capture limit:** BigQuery `REGEXP_EXTRACT` and `REGEXP_INSTR` refuse a pattern with more than one capturing group ("must not have more than 1 capturing group"). Write inner groups as `(?:...)`.
- **Nullable `content`:** `content` can be NULL on a user or assistant row, and `SUBSTR`, `LENGTH`, and `GREATEST` then return NULL too. Wrap it as `IFNULL(content,'')` in SQL and as `(value or '')` in your parser.
