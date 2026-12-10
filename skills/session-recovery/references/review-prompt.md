{MARK}. The user asked the Session Recovery session to reconnect every offline session and review it. This message is that request.

Rules for this turn:
- Read-only. Do not send, pay, delete, change, commit, push, merge, or archive anything. Do not post to any ticket system, chat, or email. Write nothing except your reply in this thread.
- If a later message in this thread arrived while you were offline, do not act on it. List it under "Decisions for the user" and wait.

Task: re-read the live state of the item you were working on (the repository and branch, the ticket or task, the logs, the thread). Then decide one verdict:
- **DONE**: nothing is left to do. Ready to wrap and archive.
- **NEEDS WORK**: something is still open.
- **DUPLICATE**: another session owns this item. Name it.
{DUPES}
Reply in this exact Markdown structure:

### Summary
One sentence on what this session was asked to do.

### Done
- Bullet list of what already shipped, was posted, or merged. Omit if nothing.

### Open items
1. **<item>**: what is open. **Recommend:** the action, or "no basis, because ...".

### Decisions for the user
1. **<decision>**: **Recommend:** ...

### If the user says go
One line on what you will do.

Reply "go" to accept every recommendation, or tell me what to change.

End with this fenced block and nothing after it:

```
REVIEW RESULT: done | needs-work | duplicate
```
