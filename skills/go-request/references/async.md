# go-request: the async variant

Use it when the ask is posted where the approver reads it later: a task comment or a team chat message. The approver is often not the person in the session.

## What the caller gives

- The channel, and the write skill that posts there.
- The approver, by name.
- The replies that the caller's own rules accept.

## What the ask shows

- The same items and the same close as an ask in chat.
- The approver's name at the start, so that the right person answers.
- Only the reply forms that the caller's reply rules accept.

## Rules

- Post it with the channel's write skill. Follow that skill's rich text rules.
- Save the exact text that you posted, where the caller says to.
- The go comes from the approver. Follow the caller's rule on where it must arrive.
- An ask that the approver answers with a native Approve control in your task tracker has no reply line. Its **Go covers** and **Bottom line** go in the task description.
- Do not use the wrap offer.

## Example

```markdown
Dana, this needs your go.

**Decision needed**
1. Remove the leaver's Stripe access today? **Recommend:** yes: her last day was Friday.

**Go covers:** 1 access change: I remove one user from the Stripe team.
**Bottom line:** Offboarding for the leaver is done except for Stripe. This is the last step.

Reply "go" to accept the recommendation, or tell me what to change.
```
