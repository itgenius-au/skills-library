# go-request: the plan id variant

Use it when the caller binds the approval to a plan file: a script writes a plan with an id, and the apply step takes that id.

## What the caller gives

- The plan id.
- What the id covers (for example the spec, the account, the steps, the time it was made).
- The time the plan expires, if the script refuses an old plan.

## What the ask shows

- The plan's content as a plan or a batch, as the skill says.
- One line with the id in a code span, shown once: `Plan id: a1b2c3d4`.
- The expiry as a time in the reader's zone, when there is one: "This plan expires at 14:20 your time."
- The close.

## Rules

- A plain go approves the plan id that the same message showed. The reader never types the id.
- You pass the id to the apply step. Do not show it in the reply line.
- An expired plan needs a new plan and a new ask. A state that did not change does not renew it.
- The caller's script and its flags do not change.

## Example

```markdown
**The plan**
1. Record the payment of USD 1,250 on invoice 5102 in Stripe. Dry run: OK.
2. Mark the invoice paid.

Plan id: `a1b2c3d4`. This plan expires at 14:20 your time.

**Go covers:** 2 writes in Stripe on one invoice. No money moves.
**Bottom line:** The customer paid invoice 5102 by bank transfer on 3 Nov. Stripe does not show it yet.

Reply "go" to run the plan, or tell me what to change.
```
