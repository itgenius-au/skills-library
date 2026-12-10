#!/usr/bin/env python3
"""Like the newest comment on a task that one person wrote (the pickup "seen" mark).

    like_story.py <task_url_or_gid> --author-gid <user gid> --personal --dry-run
    like_story.py <task_url_or_gid> --author-gid <user gid> --personal

Asana has no emoji reaction in its API; the Like is the only reaction a comment
takes. This reads EVERY story of the task (it follows next_page to the end: a
first-page read of 100 out of 122 stories once liked a September comment,
2026-11-06), takes the newest `comment_added` story whose `created_by.gid` is
--author-gid, and likes it.

  LIKED <story gid>          the Like landed (the story was read back with liked true)
  ALREADY_LIKED <story gid>  it was liked already; nothing was written (exit 0)
  FAILED <story gid>         the Like did not stick, or the read-back failed (exit 1)

No comment by that author: it says so, writes nothing and exits non-zero.

--personal likes with the personal PAT, so the Like shows the user's own name.
--dry-run reads, prints the chosen story gid and its created_at, and writes
nothing. Another workspace: --token-secret <secret> [--token-project <project>],
as in post_comment.py.
"""

import argparse
import sys

import _asana
from _asana import (
    add_token_args, extract_task_gid, fetch_token, request, token_request,
)

STORY_FIELDS = "resource_subtype,created_at,created_by.gid,liked"


def read_all_stories(task_gid, token):
    """Every story of the task: follows next_page until there is none."""
    params = {"opt_fields": STORY_FIELDS, "limit": 100}
    rows = []
    while True:
        resp = request("GET", f"/tasks/{task_gid}/stories", token, params=dict(params))
        rows.extend(resp["data"])
        nxt = resp.get("next_page")
        if not nxt:
            return rows
        params["offset"] = nxt["offset"]


def newest_comment_by(stories, author_gid):
    """The newest comment_added story by author_gid, or None. Ties go to the later row."""
    best = None
    for s in stories:
        if s.get("resource_subtype") != "comment_added":
            continue
        if (s.get("created_by") or {}).get("gid") != author_gid:
            continue
        if best is None or (s.get("created_at") or "") >= (best.get("created_at") or ""):
            best = s
    return best


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("task", help="Task GID or URL")
    p.add_argument("--author-gid", required=True,
                   help="Asana user gid of the person whose newest comment to like")
    p.add_argument("--personal", action="store_true",
                   help="Like with the personal PAT, so the Like shows the user's own name")
    p.add_argument("--dry-run", action="store_true",
                   help="Print the story it would like and write nothing")
    add_token_args(p)
    _asana.add_approved_arg(p)
    args = p.parse_args(argv)
    token_kwargs = token_request(args)
    author_gid = args.author_gid.strip()
    if not author_gid.isdigit():
        sys.exit(f"refusing to like: --author-gid {args.author_gid!r} is not a user gid")
    try:
        task_gid = extract_task_gid(args.task)
    except ValueError as exc:
        sys.exit(f"refusing to like: {exc}")

    # fetch_token stops with its own message when the secret cannot be read.
    token = fetch_token(personal=args.personal, **token_kwargs)

    stories = read_all_stories(task_gid, token)
    chosen = newest_comment_by(stories, author_gid)
    if chosen is None:
        sys.exit(f"nothing liked: no comment by user {author_gid} on task {task_gid} "
                 f"(read {len(stories)} stories)")
    gid = chosen["gid"]

    if args.dry_run:
        print(f"Would like story {gid} (created_at {chosen.get('created_at')}, "
              f"liked now: {bool(chosen.get('liked'))}) on {task_gid}. DRY RUN - nothing written")
        return
    _asana.write_gate(args)
    if chosen.get("liked"):
        print(f"ALREADY_LIKED {gid}")
        return

    # A PUT that raises may still have landed (the reply was lost after Asana applied
    # it), so the read-back decides, not the PUT.
    put_error = None
    try:
        request("PUT", f"/stories/{gid}", token, data={"data": {"liked": True}})
    except Exception as exc:
        put_error = exc
    try:
        back = request("GET", f"/stories/{gid}", token, params={"opt_fields": "liked"})["data"]
    except Exception as exc:
        print(f"FAILED {gid}")
        print(f"the Like request {'failed' if put_error else 'was sent'} and the read-back "
              f"failed ({exc}); read the comment on the task before you run this again.",
              file=sys.stderr)
        sys.exit(1)
    if back.get("liked") is True:
        if put_error:
            print(f"NOTE: the PUT raised ({put_error}) but the story reads back as liked.",
                  file=sys.stderr)
        print(f"LIKED {gid}")
        return
    print(f"FAILED {gid}")
    print(f"the Like request failed ({put_error}); the story reads back as not liked."
          if put_error else "the Like was sent but the story reads back as not liked.",
          file=sys.stderr)
    sys.exit(1)


if __name__ == "__main__":
    main()
