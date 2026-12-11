#!/usr/bin/env python3
"""Delete a comment (story) that the token's own Asana user wrote, when the owner asks.

    delete_comment.py <story_gid> --dry-run
    delete_comment.py <story_gid>

Prefer edit_comment.py: an edit keeps the comment's place in the thread. Use this
only when the owner asks for the comment to be removed. Asana lets only the
author delete a comment, so a person cannot delete a comment an agent account
posted: this script is the only way to remove one.

Before it writes, it reads the story and refuses unless the story is a comment
(not a system story such as "changed the due date") and was written by the
token's own Asana user. A delete cannot be undone, so the dry run (GETs only)
prints the full text of the comment and the task it is on, for the record.

  DELETED <story gid>   the read-back returned HTTP 404 (exit 0)
  FAILED <story gid>    the comment is still there, or the read-back failed (exit 1)

A DELETE that raises may still have landed (the reply was lost after Asana
applied it), so the read-back decides, not the DELETE.

Another workspace: --token-secret <secret> [--token-project <GCP project>],
as in post_comment.py.
"""

import argparse
import sys
import urllib.error

import _asana
from _asana import add_token_args, fetch_token, request, task_url, token_request

STORY_FIELDS = "resource_subtype,type,created_by.gid,created_by.name,target.gid,target.name,text"


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("story", help="Story (comment) GID")
    p.add_argument("--dry-run", action="store_true",
                   help="Print the comment it would delete; write nothing")
    add_token_args(p)
    _asana.add_approved_arg(p)
    args = p.parse_args(argv)
    token_kwargs = token_request(args)
    story_gid = args.story.strip()
    if not story_gid.isdigit():
        sys.exit(f"refusing to delete: {args.story!r} is not a story gid")

    # fetch_token stops with its own message when the secret cannot be read.
    token = fetch_token(**token_kwargs)

    try:
        story = request("GET", f"/stories/{story_gid}", token,
                        params={"opt_fields": STORY_FIELDS})["data"]
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            sys.exit(f"nothing deleted: story {story_gid} was not found "
                     "(already deleted, or this token cannot see it)")
        raise
    if story.get("resource_subtype") != "comment_added":
        sys.exit(f"refusing to delete: story {story_gid} is a "
                 f"{story.get('resource_subtype') or story.get('type')!r} story, not a comment")
    me = request("GET", "/users/me", token, params={"opt_fields": "gid,name"})["data"]
    author = story.get("created_by") or {}
    if author.get("gid") != me.get("gid"):
        sys.exit(f"refusing to delete: story {story_gid} was written by "
                 f"{author.get('name') or author.get('gid')}, and this token is "
                 f"{me.get('name') or me.get('gid')}. Asana lets only the author delete a "
                 "comment: use that login's token (--token-secret).")
    target = story.get("target") or {}
    task_gid = target.get("gid") or ""
    label = f"[{target.get('name') or task_gid}]({task_url(task_gid)})"

    if args.dry_run:
        print(f"Would delete story {story_gid} by {author.get('name') or author.get('gid')} "
              f"on {label}")
        print("--- comment text (keep it if the record matters) ---")
        print(story.get("text") or "")
        print("DRY RUN - nothing deleted")
        return

    _asana.write_gate(args)
    delete_error = None
    try:
        request("DELETE", f"/stories/{story_gid}", token)
    except Exception as exc:
        delete_error = exc
    try:
        request("GET", f"/stories/{story_gid}", token, params={"opt_fields": "gid"})
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            if delete_error:
                print(f"NOTE: the DELETE raised ({delete_error}) but the story is gone.",
                      file=sys.stderr)
            print(f"DELETED {story_gid}")
            print(f"Task: {label}")
            print(task_url(task_gid))
            return
        print(f"FAILED {story_gid}")
        print(f"the delete request {'failed' if delete_error else 'was sent'} and the "
              f"read-back failed (HTTP {exc.code}); read the task before you run this again.",
              file=sys.stderr)
        sys.exit(1)
    except Exception as exc:
        print(f"FAILED {story_gid}")
        print(f"the delete request {'failed' if delete_error else 'was sent'} and the "
              f"read-back failed ({exc}); read the task before you run this again.",
              file=sys.stderr)
        sys.exit(1)
    print(f"FAILED {story_gid}")
    print(f"the delete request failed ({delete_error}); the comment is still on the task."
          if delete_error else "the delete was sent but the comment is still on the task.",
          file=sys.stderr)
    sys.exit(1)


if __name__ == "__main__":
    main()
