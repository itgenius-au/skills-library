# Fix, delete and like a comment

`edit_comment.py`, `delete_comment.py` and `like_story.py`, each with `--dry-run` (GETs only). The edit and delete scripts refuse, writing nothing, unless the story is a comment written by the token's own Asana user (Asana lets only the author edit or delete); for another login's comment pass that token (`--token-secret`).

### Fix a comment in place - `edit_comment.py`

When a comment is wrong (a wrong fact, no author line, a wall of text), edit it. Do not delete it and post again: a repost loses its place in the thread and notifies everyone twice.

```bash
python3 scripts/edit_comment.py <story_gid> --html-file /tmp/fixed.html --dry-run
python3 scripts/edit_comment.py <story_gid> --html-file /tmp/fixed.html
```

- The story gid is in the `Posted story <gid>` line that `post_comment.py` prints, or in `GET /tasks/{task}/stories`. It runs the same checks as `post_comment.py` (tags, shape, author line, followers for new @mentions).
- **An edit notifies nobody.** A hand-back, a decision or a result that a person must read goes in a NEW comment. Edit in place only to fix a wrong fact, or for live progress nobody needs to be alerted to.
- The new body REPLACES the old one, and Asana keeps no old version: keep the dry run's old text if the record matters.

### Delete a comment - `delete_comment.py`

Only when the user asks for a comment to be removed; otherwise edit it in place. A delete cannot be undone: the user's ask for that comment is the go. Keep the dry run's text if the record matters.

```bash
python3 scripts/delete_comment.py <story_gid> --dry-run
python3 scripts/delete_comment.py <story_gid>
```

`FAILED <story gid>` (exit 1) means the comment is still there or the read-back failed: read the task before you run it again.

### Like a comment - `like_story.py`

Adds a Like on the newest comment a person wrote (Asana's API has no emoji reaction).

```bash
python3 scripts/like_story.py <task_url_or_gid> --author-gid <user gid> --personal --dry-run
python3 scripts/like_story.py <task_url_or_gid> --author-gid <user gid> --personal
```

`--personal` likes with the personal token, so the Like shows the user's name; without it the default token likes. `FAILED <story gid>` (exit 1): read the comment before you run it again.
