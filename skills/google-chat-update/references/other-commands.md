# Other chat-post.py commands: react, delete, edit, move

Command lines for `react`, `react-opener`, `unreact-opener`, `delete`, `edit` and `move-into-thread`. What each does and its traps: [`moves-and-reactions.md`](moves-and-reactions.md).

```bash
# React AS YOU on a message (emoji: react_emoji, else 👁)
python3 scripts/chat-post.py react spaces/SPACE_ID/messages/THREAD.MSG

# React on a thread's OPENING message unless your emoji is already there
python3 scripts/chat-post.py react-opener spaces/SPACE_ID/threads/THREAD

# Done marker: add ✅, then remove YOUR OWN 👁
python3 scripts/chat-post.py react-opener spaces/SPACE_ID/threads/THREAD ✅ --clear

# Remove YOUR OWN reaction from a thread's opener
python3 scripts/chat-post.py unreact-opener spaces/SPACE_ID/threads/THREAD

# Delete one of YOUR OWN messages. Without --yes it only previews; re-run with --yes only on the user's "go".
python3 scripts/chat-post.py delete spaces/SPACE_ID/messages/THREAD.MSG
python3 scripts/chat-post.py delete spaces/SPACE_ID/messages/THREAD.MSG --yes

# Edit one of YOUR OWN messages (preview unless --yes). Default self; --identity bot or --identity user for those accounts' posts.
python3 scripts/chat-post.py edit spaces/SPACE_ID/messages/THREAD.MSG --text-file /tmp/opener.txt
python3 scripts/chat-post.py edit spaces/SPACE_ID/messages/THREAD.MSG --text-file /tmp/opener.txt --yes

# Move a split conversation into ONE thread: preview first; --yes --expect <preview count> on the user's "go"
python3 scripts/chat-post.py move-into-thread spaces/SPACE_ID/threads/TARGET --from-thread spaces/SPACE_ID/threads/OTHER
python3 scripts/chat-post.py move-into-thread spaces/SPACE_ID/threads/TARGET --from-thread spaces/SPACE_ID/threads/OTHER \
  --message spaces/SPACE_ID/messages/STRAY.STRAY --yes --expect 7
```
