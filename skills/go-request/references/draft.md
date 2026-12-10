# go-request: the draft variant

Use it when the go sends a message or a post: an email, a chat message, a support ticket reply, a task comment.

## What the caller gives

- The draft, in full.
- Who it sends as (the name or the account).
- Every recipient, also the people on copy.
- The channel.

## What the ask shows

- The draft as a Markdown quote: `>` on every line, and a bare `>` between paragraphs. The quote marks do not go out with the message.
- One line above the quote: the channel, who it sends as, and every recipient.
- The words "sends on your go" in that line or in **Go covers**.
- The close, as the skill says. An external send always needs **Go covers**.

## Rules

- A go on the text of a draft is a go to send only when the message says that it sends.
- When the draft changes after it was shown, show the full draft again and ask again.
- Do not put a draft inside a table cell or a code block.

## Example

```markdown
**Draft reply** (Support desk, sends as Alex, to Sam Lee; sends on your go)

> Hi Sam, we refunded the double charge today.
>
> It reaches your card in 5 to 10 days.

**Go covers:** 1 support reply to Sam Lee.
**Bottom line:** Sam asked when the double charge comes back. The refund went out today, and this reply tells him.

Reply "go" to send this reply to Sam, or tell me what to change.
```

## Example: a plan with a draft

```markdown
**The plan**
1. Refund invoice 4417 to the card. **USD 120.** Dry run: OK.
2. Post the reply below to the customer in Support desk. It sends as Alex.

> Hi Sam, we refunded the double charge today. It reaches your card in 5 to 10 days.

**Go covers:** 1 refund (USD 120, we pay) and 1 support reply to Sam Lee.
**Bottom line:** Sam was charged twice for October. The refund and the reply close it.

Reply "go" to run the plan, or tell me what to change.
```
