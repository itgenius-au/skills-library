# Posting a PR review update for the code owner

Use this when a PR needs the code owner's approval and you tell them in Chat.

## 0. Approval and identity

- The skill's gates apply (`SKILL.md` "Post or draft", "Workflow"). An explicit instruction from the sender to send counts as the go. Still show the exact text with the `SEARCHED ...` line, and re-confirm if the approval is more than 60 minutes old.
- The API path posts as the bot (or as the person with admin DWD). The browser path below posts as whoever is logged in, a human: use it ONLY when the sender explicitly asked for the post to come from themselves and the API cannot do that. Otherwise use the bot path, or stop and ask. The draft must say "will post as you, via the browser".

## 1. Reply in an existing thread first

Run `chat-post.py search <space> <skill or PR term>`. If a non-stale thread exists (within the Workflow step 2 age limit), reply in it. Start a new thread only if none exists (or the previous one is stale, linking to it): a short title message (no `@mentions`), approved first, then the details as a reply, which carries the mentions.

## 2. Reply format

```
Not urgent @<code owner> @<engineering bot>

Hi <code owner first name>,

One line of intro with the PR link(s).

• What: ...
• Scope: ...
• Safety: ...
• Tested: ...
• For you to decide: ...
• Ask: your approval to merge

Thanks,
<sender first name>
```

The `@mentions` must be real ones ([`mentions.md`](mentions.md)). "Thanks," and the first name go on their OWN lines.

## 3. Browser recipe (chrome-devtools MCP)

Thread URL: `chat.google.com/u/<n>/room/<space id>/<thread id>/<thread id>` (the thread id is the first message id, repeated).

1. Open the thread URL in the sender's work Chrome profile and confirm from a snapshot which Google account the tab is signed in as. It must be the sender. Never guess `/u/<n>`; a wrong account means stop.
2. Click the thread's Reply box. Type `Not urgent ` (trailing space), then type `@` ALONE with `type_text` (`@Name` in one go may not open the list; `Shift+2` types a digit).
3. Snapshot, click the person or app in the `option` rows, confirm the chip. Repeat for the second mention.
4. Paste the body (from the blank line after the mention line to "Thanks,") with `evaluate_script`: dispatch a `ClipboardEvent('paste')` on `document.activeElement` with a `DataTransfer` holding the body as `text/plain`. If it lands flat, type the lines with `Shift+Enter` between them.
5. `Control+End`, `Shift+Enter`, type the sender's first name. A plain Enter sends early: never use it.
6. Screenshot: right account, both chips on the right people, right formatting. Fix before Send.
7. Click the ENABLED "Send message" button in the thread panel (the main composer's is disabled), ONCE.

For a new thread: type the approved title in the space composer, send with `submitKey` Enter, click the new message, then "Reply in thread", then steps 2 to 7.

## 4. Side effects and failure paths

- After Send, read the thread back (`read-thread <thread> --full`): reply there, sender right, mentions rendered. Never click Send twice; after an uncertain send read the thread before any retry.
- If the mention list never opens, STOP: plain-text `@Name` does not notify. If Send stays disabled, stop and tell the sender.
- An unsent draft left in the reply box after a failure: clear it or tell the sender. A new thread whose later steps fail leaves its title orphaned: report it.
