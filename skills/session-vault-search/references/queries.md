# Query recipes

Run these against your own vault. Replace `PROJECT` with your GCP project (`your-gcp-project`) and
`DS` with your dataset (default `claude_memory_vault`). From the shell, prefix with the isolated
config so you query as the vault SA:

```
CLOUDSDK_CONFIG=~/.config/gcloud-vault bq query --nouse_legacy_sql '<SQL>'
```

**Recent sessions**

```sql
SELECT session_id, MIN(timestamp) AS started, MAX(timestamp) AS last, COUNT(*) AS rows
FROM `PROJECT.DS.messages`
GROUP BY session_id
ORDER BY last DESC
LIMIT 20;
```

**Search content**

Searches `content`, `tool_calls`, and `tool_results` together, not just message text, and
reports which column matched in `matched_in`. Uses `STRPOS`, not `LIKE`: in `LIKE`, `_`
matches any character, so `%tool_use_id%` also matches a `tool-use-id` tag. `tool_calls` /
`tool_results` are stringified JSON, so newlines inside them show as `\n`, and older rows may
show non-ASCII text as `\uXXXX` escapes: search a plain ASCII fragment for a term that has
accents. This reads roughly 4.4x the bytes of a content-only search over the same window
(measured 2026-09-28, 90-day window: about 2.4 GiB vs 0.6 GiB). Widen the window, or drop the
time filter, for older history.

```sql
WITH q AS (SELECT LOWER('stripe webhook') AS t),
hits AS (
  SELECT m.timestamp, m.role, m.machine,
    CONCAT(IFNULL(m.content, ''), ' ', IFNULL(m.tool_calls, ''), ' ', IFNULL(m.tool_results, '')) AS hay, q.t,
    CASE WHEN STRPOS(LOWER(IFNULL(m.content, '')), q.t) > 0 THEN 'content'
         WHEN STRPOS(LOWER(IFNULL(m.tool_calls, '')), q.t) > 0 THEN 'tool_calls'
         ELSE 'tool_results' END AS matched_in
  FROM `PROJECT.DS.messages` m CROSS JOIN q
  WHERE m.timestamp >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 90 DAY)
    AND (STRPOS(LOWER(IFNULL(m.content, '')), q.t) > 0
      OR STRPOS(LOWER(IFNULL(m.tool_calls, '')), q.t) > 0
      OR STRPOS(LOWER(IFNULL(m.tool_results, '')), q.t) > 0))
SELECT timestamp, role, machine, matched_in,
  SUBSTR(hay, GREATEST(1, STRPOS(LOWER(hay), t) - 200), 500) AS snippet
FROM hits ORDER BY timestamp DESC LIMIT 50;
```

**Models used per session**

```sql
SELECT session_id, model, COUNT(*) AS rows
FROM `PROJECT.DS.messages`
WHERE model IS NOT NULL
GROUP BY session_id, model
ORDER BY session_id;
```

**Activity by machine (last 7 days)**

```sql
SELECT machine, COUNT(DISTINCT session_id) AS sessions, COUNT(*) AS rows
FROM `PROJECT.DS.messages`
WHERE timestamp > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 7 DAY)
GROUP BY machine
ORDER BY rows DESC;
```

**Token usage per day (deduped by call, approximate)**

`request_id` and `message_id` are NULL on vault rows, and one API call writes one row per content block,
each with the same usage. So a plain `SUM` over rows counts many calls two or more times. Dedupe on
`(session_id, input_tokens, cache_read_input_tokens)` and take `MAX(output_tokens)`: rows of one call can
carry different output counts. The result is close, not exact: two calls in one session with the same input
and cache-read counts (a retry, for example) merge into one. Run it through `vault-query.sh` as written: the
wrapper refuses a `;`. Rows with model `<synthetic>` are limit notices, not calls. Codex token counts
are separate rows: `event_type = 'token_count'` with `role = 'system'`. For cost, fetch the live price page;
never hardcode a rate.

```sql
WITH calls AS (
  SELECT session_id, input_tokens, cache_read_input_tokens,
         MIN(timestamp) AS ts,
         ANY_VALUE(cache_creation_input_tokens) AS cache_write,
         MAX(output_tokens) AS output_tokens
  FROM `PROJECT.DS.messages`
  WHERE role = 'assistant' AND output_tokens IS NOT NULL
    AND IFNULL(model, '') != '<synthetic>'
  GROUP BY session_id, input_tokens, cache_read_input_tokens
)
SELECT DATE(ts) AS day, COUNT(*) AS calls,
       SUM(input_tokens) AS input_tokens,
       SUM(cache_read_input_tokens) AS cache_read,
       SUM(cache_write) AS cache_write,
       SUM(output_tokens) AS output_tokens
FROM calls
GROUP BY day
ORDER BY day DESC
LIMIT 30
```

**Which account a session ran under, when `organization_uuid` is NULL**

The vault does not yet store the account, so infer it. Use these sources in this order, and label each
answer **confirmed** (the first source) or **probable** (any other):

1. A transcript where the user ran `/status`, or read `oauthAccount` in `~/.claude.json`.
   Also confirmed: the `userEmail` system reminder in the session's `api-request-blob` rows names
   the signed-in account. A switch inside one session shows as a later reminder that says the
   session context "was re-read after the account changed", with the new address (search
   `account changed`: the exact wording may differ by Claude Code version). Every later blob
   repeats the whole request, so take `MIN(timestamp)` of the blob rows that hold the new address:
   that is the turn of the switch, not a separate clock. Label each time range with its own
   account. No reminder in the blob rows means the capture lacks it, not that the account is
   personal: fall through to the next source and say so.
2. Limit notices (`<synthetic>` rows, `role = 'assistant'`, `model = '<synthetic>'`): "org's monthly
   spend limit" means an organization seat; "individual spend limit" means a personal plan. To check
   whether a session hit a usage limit, read the same rows for `hit your` ("You've hit your weekly
   limit") as well as `spend limit`. Do not use `is_rate_limit`: no capture script writes it (it is a
   "future enrichment" column, see `bq-schema.md`), so it is empty on every row. Before you report
   "no limit hit", count that vault's `<synthetic>` rows: when there are none, report "not
   detectable from this vault", not "no limit".
3. Models tied to a specific tier or plan.
4. Your organization's seat or usage report, if available.
5. The user's own words.

**Currently-live sessions (the `session_heartbeat` table needs `logging.heartbeat_enabled` set via `session-vault-setup`)**

```sql
SELECT session_id, machine, project_dir, git_branch, MAX(last_active) AS last_active
FROM `PROJECT.DS.session_heartbeat`
GROUP BY session_id, machine, project_dir, git_branch
HAVING last_active > TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 2 MINUTE)
ORDER BY last_active DESC;
```

**Skill trigger audit (how people actually ask for a skill)**

Use this to tune a skill's `Triggers on:` list from real usage. Run the three queries in order.
Set `skill_name` to the skill's folder name (for example `my-skill`). It also
matches the plugin prefix (`my-plugin:`) and any older name that contains it.

1. Count the runs, from main sessions and from subagents:

```sql
WITH q AS (SELECT 'your-skill-name' AS skill_name),
calls AS (
  SELECT m.session_id, m.timestamp, IFNULL(m.is_sidechain, FALSE) AS from_subagent,
    REGEXP_EXTRACT(m.tool_calls, r'"skill":\s*"([^"]+)"') AS skill
  FROM `PROJECT.DS.messages` m CROSS JOIN q
  WHERE m.role = 'assistant'
    AND STRPOS(IFNULL(m.tool_calls, ''), '"Skill"') > 0
    AND STRPOS(REGEXP_EXTRACT(m.tool_calls, r'"skill":\s*"([^"]+)"'), q.skill_name) > 0
  QUALIFY ROW_NUMBER() OVER (PARTITION BY m.uuid ORDER BY m.timestamp) = 1
)
SELECT skill, COUNT(*) AS runs, COUNTIF(from_subagent) AS from_subagents,
  MIN(timestamp) AS first_run, MAX(timestamp) AS last_run
FROM calls GROUP BY skill ORDER BY runs DESC;
```

2. Show the user prompt just before each main-session run. This is the wording that made
   Claude pick the skill. A pickup, handoff, or other automated prompt carries no human
   wording: skip those rows.

```sql
WITH q AS (SELECT 'your-skill-name' AS skill_name),
calls AS (
  SELECT m.session_id, m.timestamp, m.uuid
  FROM `PROJECT.DS.messages` m CROSS JOIN q
  WHERE m.role = 'assistant'
    AND STRPOS(IFNULL(m.tool_calls, ''), '"Skill"') > 0
    AND STRPOS(REGEXP_EXTRACT(m.tool_calls, r'"skill":\s*"([^"]+)"'), q.skill_name) > 0
    AND NOT IFNULL(m.is_sidechain, FALSE)
  QUALIFY ROW_NUMBER() OVER (PARTITION BY m.uuid ORDER BY m.timestamp) = 1
),
prompts AS (
  SELECT session_id, timestamp,
    REGEXP_REPLACE(content, r'(?s)^\s*(<system-reminder>.*?</system-reminder>\s*)+', '') AS text
  FROM `PROJECT.DS.messages`
  WHERE role = 'user' AND NOT IFNULL(is_sidechain, FALSE) AND content IS NOT NULL
    AND STRPOS(content, 'Base directory for this skill') = 0
    AND STRPOS(content, '<task-notification>') = 0
    AND STRPOS(content, 'tool_use_id') = 0
)
SELECT c.timestamp, c.session_id, SUBSTR(p.text, 1, 400) AS prompt_before
FROM calls c
JOIN prompts p ON p.session_id = c.session_id AND p.timestamp <= c.timestamp AND TRIM(p.text) != ''
QUALIFY ROW_NUMBER() OVER (PARTITION BY c.uuid ORDER BY p.timestamp DESC) = 1
ORDER BY c.timestamp DESC;
```

3. Find asks that did NOT run the skill. Put the wordings from step 2, and likely variants
   (other word orders, other nouns), in `phrases`. `fired = false` means no run in the same
   session within 30 minutes. Check a few by hand: the work may have been done another way.

```sql
WITH q AS (SELECT 'your-skill-name' AS skill_name),
phrases AS (SELECT p FROM UNNEST(['first wording', 'second wording']) AS p),
calls AS (
  SELECT m.session_id, m.timestamp
  FROM `PROJECT.DS.messages` m CROSS JOIN q
  WHERE m.role = 'assistant'
    AND STRPOS(IFNULL(m.tool_calls, ''), '"Skill"') > 0
    AND STRPOS(REGEXP_EXTRACT(m.tool_calls, r'"skill":\s*"([^"]+)"'), q.skill_name) > 0
),
prompts AS (
  SELECT session_id, timestamp, content AS text
  FROM `PROJECT.DS.messages`
  WHERE role = 'user' AND NOT IFNULL(is_sidechain, FALSE) AND content IS NOT NULL
    AND STRPOS(content, 'Base directory for this skill') = 0
    AND STRPOS(content, '<task-notification>') = 0
    AND STRPOS(content, 'tool_use_id') = 0
  QUALIFY ROW_NUMBER() OVER (PARTITION BY uuid ORDER BY timestamp) = 1
)
SELECT pr.timestamp, pr.session_id, ph.p AS phrase,
  EXISTS (SELECT 1 FROM calls c WHERE c.session_id = pr.session_id
          AND c.timestamp BETWEEN pr.timestamp AND TIMESTAMP_ADD(pr.timestamp, INTERVAL 30 MINUTE)) AS fired,
  SUBSTR(pr.text, GREATEST(1, STRPOS(LOWER(pr.text), ph.p) - 100), 300) AS snippet
FROM prompts pr CROSS JOIN phrases ph
WHERE STRPOS(LOWER(pr.text), ph.p) > 0
ORDER BY pr.timestamp DESC
LIMIT 200;
```

Then add each wording that is missing to the skill's `Triggers on:` list. Add one pattern
sentence for the shared word parts (for example "any mix of deep/full + customer +
review/search/check, in either word order"), so new variants also match. The `description`
has a 1024-character limit: tighten the other wording if the list does not fit.

**A listed trigger word is not always enough on its own.** Even when a skill lists a generic
trigger phrase such as "summarize", it can still miss everyday phrasing unless the user names
the skill directly. For everyday wording, also add a routing hint to your `CLAUDE.md` or
session-start instructions.

**Script: steps 2 and 3 in one run, across one or more vaults.** `scripts/trigger-audit.py` reports, per ask
group, how many human asks the skill caught within N minutes, and lists the misses. It also names any other
skill that ran in that window.

```
python3 scripts/trigger-audit.py --skill your-skill-name \
  --family "status=where are we|what are we doing|what.?s left" \
  --family "summary=summar|recap|tl;?dr"
```

- With no `--vault`, it reads your own vault as the vault SA.
- Each `--vault your-project` reads that project's `claude_memory_vault` with your normal gcloud account. Use
  this only for vaults you are allowed to read.
- `--since` defaults to the skill's first run. `--show hits|misses|all` picks the rows to print, and `--json`
  saves every row.
- Read the misses by hand. A miss can be a false positive, or work that was done another way.
