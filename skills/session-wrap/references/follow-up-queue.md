# Follow-up rows: write them so they can be checked, and work a queue of them

Read this at Step 7 when you group open items for the ask, at Step 9 when you write `Follow-ups:` lines, and whenever you work a queue of follow-up rows that earlier wraps left open.

## Contents

- [Write a follow-up row](#write-a-follow-up-row)
- [Work a queue of follow-up rows](#work-a-queue-of-follow-up-rows)

## Write a follow-up row

- **Carry the ids a later read needs:** the task, invoice, customer, conversation, PR or contact id, as a link where one exists. A row with no id cannot be checked later.
- **Name the risk class:** money, security, legal, customer, own data, or none. A row with no live risk is not worth a follow-up: recommend drop, and the user's word closes it.

## Work a queue of follow-up rows

1. **Cut by age first.** A row more than about two weeks old is recommended for cancelling by default (the user's word closes it), unless it still carries a live money, security, legal, customer or own-data risk. Say the age in the ask.
2. **Group into cohorts before any hand-off.** Never offer one go that hands dozens of rows to build sessions. Put every open row in exactly one cohort by kind (for example deferred tooling, expired checks, money, customer and staff threads, agent ops, the owner's decisions, the owner's devices). Check coverage: no row twice, none missing. Give each cohort one recommendation: drop, keep, or sweep read-only. A cohort counts as one item in the [`go-request`](../../go-request/SKILL.md) table.
3. **Close a row only on direct evidence:** a live read made now, after the row's date, or a named, active owner for its last step. These are not a close: a passed date, a "deferred" record, a PR merged before the row was written, or one part of a compound row done. Test every close against this list in one pass before the review gate.
4. **A row names a topic, not the decision.** Before you recommend a change to terms, pricing or policy, find the task that owns the topic and read its description and every comment.
5. **Re-read a sub-agent's "not found"** when it contradicts a read you already made. It is a lead, not a result: check it yourself before you relay it.
