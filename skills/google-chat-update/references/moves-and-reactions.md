# Move messages into one thread; reactions

## Move messages into one thread

The Chat API cannot move a message to another thread. `move-into-thread` does the next best thing: it re-posts each message **as its author** in the target thread, oldest first, then deletes the originals as their authors. Use it when someone asks to bring a split conversation into one place.

- **It acts as other people, so it needs the user's "go" on the preview.** Show the preview (each message's time, author and text). The `--yes` run needs `--expect <N>`, the count the preview showed. A different count means someone posted or deleted in the meantime: the run stops with nothing changed, so show the new preview.
- **Which key.** Set `move_sa_secret` (and `move_sa_project`) to the DWD key you want to post as other people with. Without it, `admin_sa_secret` is used. The preview names the key. The key's DWD grant needs the broad `chat.messages` scope and `admin.directory.user.readonly` (the command resolves each author's email). Pick the key intentionally if a shared DWD key should not post as teammates.
- **Move the whole conversation.** Pass every source thread with `--from-thread` (all its messages, replies included) and any stray single message with `--message`. Moving only part of it leaves the conversation split.
- **What changes:** each copy shows the time of the move; formatting is kept, @mentions stay live, and a Drive attachment becomes a link. An uploaded file, an app's message, a card-only message and a suspended author's message are refused before any write.
- **Safety:** each copy is read back before the next post; the sources are re-read after the posts and, if they changed, nothing is deleted (exit 3). A re-run after a stop skips a message already copied (same author and text, newer than the original, not matched to another). A newer identical message by the same author would also match: the preview marks each `[already copied: ...]`, so check those lines before the go.
- **Exit codes:** 0 moved (or nothing to move); 3 the sources changed (nothing deleted). Any other non-zero exit: read stderr. A line starting `REFUSED`, `STOP` or `Invalid` means nothing was written; a `STOPPED` report says which copies were posted and which originals were deleted.

## React (pickup emoji)

`react <message> [emoji]` adds a reaction to ONE message **as you** (never the bot). For a thread pickup marker use `react-opener` below; plain `react` is for single messages.

- **Emoji:** the CLI arg, else `react_emoji`, else 👁.
- **Token source** (all mint the BROAD `chat.messages` scope), by precedence or forced with `react_token_source` (`personal_oauth` | `gcloud-adc` | `admin_dwd`): (1) `personal_oauth_secret`, a Secret Manager user OAuth `{client_id, client_secret, refresh_token}` consented for `chat.messages`; (2) `personal_token_source: "gcloud-adc"`, after `gcloud auth application-default login --scopes=openid,https://www.googleapis.com/auth/chat.messages` once; (3) `admin_sa_secret` + `dwd_subject`.
- **Scope trap:** a reaction needs the broad `chat.messages`, not `chat.messages.create` (cannot react) nor `chat.messages.reactions.create` (often not granted). The **bot SA cannot react** (`unauthorized_client`; app auth cannot post reactions).
- Message names are dot-joined: `spaces/{s}/messages/{thread}.{msg}` (the slash form returns 400). A non-zero exit is a real failure: fix the config, do not blind-retry. `--dry-run` previews.

### react-opener

`react-opener <thread> [emoji]` reacts **as you** on a thread's OPENING message and skips when your own emoji is already there (one pickup marker on the thread head). Pass a **thread** name (`spaces/{s}/threads/{t}`, from the `thread=` field of `list`). With `✅` it serves as a done marker; the skip check is per emoji, so an existing 👁 does not block the ✅.

- It takes the thread's first message (`orderBy=createTime ASC`); an empty result hard-fails. It compares emoji with variation selectors stripped. Without `self_user_id` it cannot run the skip check, so it warns and reacts anyway. An HTTP 409 (reaction exists) counts as success. One react token serves the thread list, `reactions.list` and `reactions.create`.
- **`--clear [emoji]`:** adds the ✅, checks it landed as you, and only then removes your own pickup react (`react_emoji`, else 👁); pass an emoji to remove a different one. If the ✅ fails or lands under the wrong identity, the 👁 stays; if the ✅ is already there, a re-run still removes the 👁. Needs `self_user_id`.
- **`unreact-opener <thread> [emoji]`** removes your own reaction from the opener (filtered by `user.name`, checked again in the script), reads the opener back and exits 1 if it is still there; no match prints "nothing to remove", exit 0. Needs `self_user_id`.
- `--dry-run` mints no token and makes no network call.
