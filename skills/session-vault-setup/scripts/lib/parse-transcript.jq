# parse-transcript.jq - turn one Claude Code transcript (.jsonl) into vault rows.
#
# Used by sync-transcripts-to-bq.sh. Run with `jq -c -n` so `inputs` streams the file and
# `foreach` can carry state from one line to the next. Args (all --arg):
#   $sid       session id (the transcript's file name)
#   $pdir      project dir the transcript belongs to
#   $machine   machine identifier
#   $first_ts  the first timestamp found anywhere in the file, or "" if it has none
#
# TIMESTAMPS. Most lines carry their own. "file-history-snapshot" lines (Claude Code's record
# of which files a turn touched) do not. Before 2026-09-22 an untimed line was stamped with the
# clock at sync time, so a backfill of old sessions wrote thousands of snapshot rows dated the
# day of the backfill (42 sessions, 2,619 rows, one August session gained 35 September rows),
# and "sessions per day" over-reported that day 22x. Now an untimed line takes the timestamp
# of the nearest earlier timed line in the same file; a leading untimed line takes the file's
# first timestamp; the clock is used only when the whole file has no timestamps at all.

def valid_ts: type == "string" and test("^[0-9]{4}");

def text_of:
  if .message.content then
    (.message.content | if type == "array" then
        [.[] | select(type == "object" and .type == "text") | .text] | join("\n")
    else . end)
  elif .content then
    (if .content | type == "array" then
        [.content[] | select(type == "object" and .type == "text") | .text] | join("\n")
    elif .content | type == "string" then .content
    else "" end)
  elif .snapshot then
    (.snapshot | tostring | .[0:1000])
  else "" end;

# Guard on array type: iterating a string .content throws and would drop the whole row.
def tool_calls_of:
  if (.message.content | type) == "array" then
    [.message.content[] | select(type == "object" and .type == "tool_use")] | if length > 0 then . else null end
  elif (.content | type) == "array" then
    [.content[] | select(type == "object" and .type == "tool_use")] | if length > 0 then . else null end
  else null end;

def tool_results_of:
  if (.message.content | type) == "array" then
    [.message.content[] | select(type == "object" and .type == "tool_result")]
  elif (.content | type) == "array" then
    [.content[] | select(type == "object" and .type == "tool_result")]
  else [] end;

foreach inputs as $rec
  ({last: $first_ts};
   # UPDATE: remember the latest timed line seen so far.
   (($rec.timestamp // "") as $t | if ($t | valid_ts) then .last = $t else . end);
   # EXTRACT: build the row for this line (or nothing).
   .last as $last
   | $rec
   | (.role // .type // "unknown") as $role
   | (.timestamp // "") as $own
   | text_of as $content
   | tool_calls_of as $tool_calls
   | tool_results_of as $tool_results
   | ($content == "" and $tool_calls == null and ($tool_results | length) > 0) as $pure_tool_result
   | (.model // "") as $model
   # Skip progress events and empty content (too noisy for vault).
   | select($role != "progress" and ($content != "" or $tool_calls != null or $pure_tool_result))
   | {
       "session_id": $sid,
       "timestamp": (if ($own | valid_ts) then $own
                     elif $last != "" then $last
                     else (now | strftime("%Y-%m-%dT%H:%M:%S.000000Z")) end),
       "role": (if $pure_tool_result then "tool" else $role end),
       "content": $content,
       "tool_calls": (if $tool_calls then ($tool_calls | tostring) else null end),
       "tool_results": (if $pure_tool_result then ($tool_results | tostring) else null end),
       "project_dir": $pdir,
       "model": $model,
       "client": null,
       "machine": $machine
     }
   | if $pure_tool_result then . + {"event_type": "tool_result"} else . end
  )
