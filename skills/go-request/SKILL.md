---
name: go-request
description: "Shape an ask for approval of a hard-list action (send, money, delete, authz) so one word answers it: what the go covers, the bottom line, one reply line. Triggers on: go request, ask for a go, approval ask, needs a go."
---

# Go request

One format for every ask that must wait for a "go". Most work needs no go at all (section 1). The reader sees in seconds what a go does and why.

## 1. Ask or act

- **Ask only for high-risk or irreversible actions:** a send to another person, a money move, a delete or other irreversible step, an authz or secret change, a data migration, or a manual deploy outside your normal CI/CD path. A read or a skill step with its own OK rule keeps it. A real choice only the owner can make (two plans the agent cannot tell apart) also asks.
- Everything else: do it, then report once. That covers merging your own non-deploy PRs, doc, skill and memory edits, read-only work, retries, and the next step of a plan already shown. If your standing rules allow an action, do not ask.
- **A go covers only the items of the message it answers, in the thread they belong to.** When a shown follow-on is another thread's work, ask which thread the go answers before acting.
- **Ask once.** Name every later step that the go runs ("then I merge it"). One go covers them all. Before a later step that waits for a time or a run ("tonight", "after the 23:00 run", a scheduled check), run `date -u` and convert the target from the relevant timezone. If that exact run or time is already past, do a read-only check now, unless the read has its own OK rule, and leave the wait out of the ask. Keep a wait the plan wants on purpose (a soak or cooldown), and never let yesterday's run stand in for today's.

## 2. The items

- **One decision is best. Show 5 items at most per go.** With more open items, show the 3 to 5 most urgent, say in one line how many wait, and offer the next batch after the go. A batch of like items that is one kind of action (for example 14 refunds of one cause) counts as one item; the batch variant shows it.
- Each decision is a closed question that a yes or a no answers. Use lettered options only when it cannot be one. Then mark exactly one option as recommended, and say what each does.
- Each decision has a recommendation and its reason: `**Recommend:** yes: <the reason, one plain line>`. With no basis for one, write `**No recommendation:** <why>` and name the item under **Not covered**.
- **Show the thing itself.** The draft, table or diff is in the ask, not behind a link.
- **Show a draft as formatted text, not a code block.** When the go covers prose (a post, an email, ticket notes, a comment), show it in the reply as normal formatted text: headings in bold, bullets as a real list, or a quote block. Never put it in a fenced code block: it is hard to read. A code block is only for code, SQL or commands. The stored value can stay plain text; only the display changes.
- **List every write the plan depends on as its own line.** That includes a prerequisite step that only makes the named fix possible (an unmatch before a re-match, a removal before a rebook). An unlisted prerequisite is not covered by the go.
- **Name each change the person did not ask for.** The shown thing (a mockup, a draft, a plan) can remove or change something that exists today. When the person did not ask for that change, name it on its own line above **Go covers**. One line can list several such changes. Every later ask that shows a revised version keeps that line while the change stays.
- **State each value once.** A guard range, an amount or a count appears in one place in the ask (the **Go covers** line), never with two different values in the same message.
- **Nothing typed after "go" is ever required:** no amount, id, name, hash or second word. The amount and the payee are in the text that the go approves. A skill that still asks for a typed value keeps its own rule: do not reformat that ask.
- **Never show two live numbered lists at once** (for example a go table and numbered reply drafts). Letter one of them (A, B, C); the go items keep their numbers. Otherwise a reply like `"1 ok 2 ... 3 ..."` is ambiguous.
- Chat text only, never the pop-up. Exact names go in code spans, unless the reader can open it: then a link.

## 3. The close

The close ends the message, in this order:

1. `**Go covers:**` one line: what a plain go runs (the count and kind of actions, the money and who pays, who receives a send, the build size, every later step). Add `**Not covered:**` for an item that needs its own answer or a later go. Required for two or more actions, and for any of: money, a delete, an access change, an external send, a build, a session wrap. A single low-risk action names itself in the reply line.
2. `**Bottom line:**` the original issue or request first, then what the go does. 60 words at most (full rule: `exec-summary`).
3. The reply line: `Reply "go" to <what the go does>, or tell me what to change.`

- The action is a few plain words with no comma: "accept every recommendation", "run the plan".
- Teach no reply grammar: no "go 1 3", no "answer by number", no second word.
- A notice that is not an ask goes above **Go covers**. Nothing follows the reply line, except one closing line or fenced result block that a caller's parser or standing rule needs last (for example the `session-wrap` closing line).
- A reminder is one line that says again what the go does.
- **Read the reply before any step runs.** Words that could mean "do it" or "drop it" ("you can close out") are not a go: hold every item they touch and ask in one line first. A plain decline drops the item with no ask.

## 4. The wrap offer

When the go would finish this window's work, offer the session wrap in the same go, only when all four are true:

1. Nothing is under **Not covered**, and no question to the user is open.
2. Nothing waits on another person or on a timed check.
3. The actions are few and quick to verify (a merge, a send, a doc update), not a long build or deploy.
4. The user has not signalled more work.

Then end **Go covers** with "then a session wrap", and write `Reply "go" to run it and wrap, or tell me what to change.` After the steps succeed, start `session-wrap` in done mode.

- "go, no wrap" skips the wrap. So does a go with words that add work: say so in one line, and offer it again at the next ask.
- If a step fails, fix it and retry when the fix is in your hands. If it still fails, stop and report. Do not wrap.
- **Never offer it** in an automated pickup session, in a subagent, when the ask is itself a wrap ask, or at a gate inside a skill's flow where the skill has a next step after the go (a spec sign-off that leads to a plan).

## 5. Variants

- **decisions** (the default): section 2.
- **plan**: numbered steps that the go runs in order, one line each, with the evidence (a dry run), and an undo only where a step cannot be reversed.
- **draft**, **batch**, **plan id**, **async**: read the file when the ask needs it: [`draft.md`](references/draft.md), [`batch.md`](references/batch.md), [`plan-id.md`](references/plan-id.md), [`async.md`](references/async.md).

Variants combine: a plan with a draft, a batch with a plan id.

## 6. When a skill calls this one

- The caller owns when to ask, who approves, its content, its checks and its reply parser. This skill owns how the ask reads. Never drop a caller's gate, check or step.
- A caller with a reply parser shows only what its parser accepts. Two gates stay two asks. An item-by-item ask stays item by item.
- Load this skill once in a session.
- `scripts/go_reading.py` is the single source of truth for parsing approval replies: `reads_as_go` reads one message, `go_still_valid` decides whether a session's newest go still counts. Any caller or guard should import it rather than maintaining a separate parser. Change the reading there and in its tests, never in a caller.

## Examples

Decisions:

```markdown
**Decision needed**
1. Refund all 14 customers now? **Recommend:** yes: the fault is ours, and refunds close it today.

**Go covers:** 14 refunds, USD 3,420 in total, and we pay.
**Bottom line:** A retry job charged 14 customers twice on 1 Sep. The refunds close it.

Reply "go" to accept the recommendation, or tell me what to change.
```

Plan, with the wrap offer:

```markdown
**The plan**
1. Send the renewal reminder email to the customer (draft below).
2. Delete the expired test invoice (dry run attached).

**Go covers:** 1 customer email and 1 delete, then a session wrap.
**Bottom line:** You asked to close out the renewal. These two steps finish it.

Reply "go" to run it and wrap, or tell me what to change.
```

## Rules and gotchas

- **The reply line's action must be one phrase with no comma.** Keep the template in `canonical-lines.txt` beside this file (`Reply "go" to <action>, or tell me what to change.`) with no comma inside `<action>`.
- **Keep the standard reply line.** Homemade forms (such as `Reply "go" for items 1 to 3.` or `Reply **go** for A, or **B**.`) or asks that teach extra words (`go except 3`, `go B`) add friction and ambiguity. Write the standard line and mark one option as recommended, or write **No recommendation** and put the item under **Not covered** (section 2). Show one table at a time; when a go could answer two threads, ask which one it answers (section 1).
- **A go received more than 6 hours after its ask needs a fresh read.** State in one line what you read again and confirm that the underlying state is unchanged; if it changed, show the change and ask again. High-risk approvals (money, deletes, access changes, and external sends) still lapse after 60 minutes.
- **Never include a new recurring job or reminder in a go table unless the user asked for it in their own words.** Name it under **Not covered** as a suggestion, and set it up only when the user explicitly requests it. A one-off timed check that is a later step of the go stays in the go (section 1).
- **Merging your own non-deploy PR is not an ask.** Your own non-deploy PR merges and doc or skill edits can be done and reported directly, while builds and deploys keep their own gates.
