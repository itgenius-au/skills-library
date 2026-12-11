#!/usr/bin/env python3
"""Post a PROJECT status update (POST /status_updates, parent = a project gid).

    post_status_update.py <project gid|url> --title "<title>" --status on_track|at_risk|off_track|on_hold|complete
                          (--text "<plain text>" | --text-file body.txt | --html-file body.html) [--dry-run]

--status has no default: the person picks the colour, the agent never does.
The five values are Asana's own status_type values for a project.

Steps: refuse an empty body or a tag a status update cannot hold; read the
project's recent status updates and refuse when one with the same title AND the
same text was posted in the last 24 hours (--allow-duplicate overrides; a failed
read stops the run, nothing is posted); POST once (no retry); read the update back
and compare title, status_type and the text.

A status update takes fewer tags than a comment: only <strong> <em> <ul> <ol>
<li> <a>. An <hr> makes Asana store the WHOLE update as escaped text, so it is
refused here, and the comment shape check (summary, <hr>, details) is not used.
With your own PAT the text starts with the author line, as a comment does.

Output and exit codes:
  Posted status update <gid> <url>   0  posted and read back
  FAILED ...                         1  the read-back differs, or the POST failed and nothing landed
  UNCERTAIN ...                      1  a read after the POST failed: check the project's Progress tab first
  (a refusal before any write)       1  duplicate, empty body, bad tag, unreadable token or list
A dry run prints the project, title, status and body and writes nothing.
"""

import argparse
import html
import json
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import _asana

STATUSES = ("on_track", "at_risk", "off_track", "on_hold", "complete")
STATUS_TAGS = frozenset({"body", "strong", "em", "ul", "ol", "li", "a"})
DUPLICATE_WINDOW = timedelta(hours=24)
LIST_FIELDS = "title,status_type,text,created_at"
READ_FIELDS = "title,status_type,text,html_text,permalink_url"
def _author_strip_re():
    labels = {"claude", (_asana.AUTHOR_LABEL or "Claude").lower()}
    alt = "|".join(re.escape(label) for label in sorted(labels, key=len, reverse=True))
    return re.compile(rf"^\s*Written by (?:{alt})(?: for [^.]*)?\.\s*", re.IGNORECASE)


def _now():
    return datetime.now(timezone.utc)


def _key(body, is_html=False):
    """A body for comparing: no author line, no whitespace or case. Punctuation stays, so -1,000
    and 1,000, or 1.5 and 15, never read as the same text. Tags are stripped (and entities
    decoded) only from an HTML body: a plain text "a < b and c > d" keeps every character,
    as does the API's plain `text` field."""
    plain = html.unescape(re.sub(r"<[^>]+>", " ", body or "")) if is_html else (body or "")
    plain = _author_strip_re().sub("", plain)
    return re.sub(r"\s+", "", plain).lower()


def _is_recent(row):
    stamp = row.get("created_at")
    if not stamp:
        return True  # no date: assume it is recent, the safe side for a duplicate check
    try:
        when = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
    except ValueError:
        return True
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    return _now() - when <= DUPLICATE_WINDOW


def _recent(project, token):
    """The project's status updates as returned (up to 100); ordering is not relied on."""
    resp = _asana.request("GET", "/status_updates", token,
                          params={"parent": project, "limit": 100, "opt_fields": LIST_FIELDS})
    return resp.get("data") or []


def _same(row, title, body, is_html=False):
    return (row.get("title") or "").strip() == title.strip() and _key(row.get("text")) == _key(body, is_html)


def _bad_tags(body_html):
    return sorted({t.lower() for t in _asana._TAG_RE.findall(body_html or "")} - STATUS_TAGS)


def _mark(data, token):
    if "html_text" in data:
        data["html_text"] = _asana.add_author_line(data["html_text"], token)
    else:
        data["text"] = _asana.add_author_line_text(data["text"], token)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("project", help="Project GID or URL")
    p.add_argument("--title", required=True, help="Status update title")
    p.add_argument("--status", required=True, choices=STATUSES,
                   help="Colour: on_track (green), at_risk (yellow), off_track (red), on_hold, complete. "
                        "No default: the person chooses.")
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument("--text", help="Plain text body")
    g.add_argument("--text-file", help="Path to a UTF-8 plain text body")
    g.add_argument("--html-file", help="Path to an HTML fragment (strong, em, ul, ol, li, a only)")
    p.add_argument("--dry-run", action="store_true", help="Print what would be posted; write nothing")
    p.add_argument("--allow-duplicate", action="store_true",
                   help="Post even when the same title and text was posted in the last 24 hours")
    _asana.add_token_args(p)
    _asana.add_approved_arg(p)
    args = p.parse_args(argv)
    token_kwargs = _asana.token_request(args)

    title = args.title.strip()
    if not title:
        sys.exit("refusing to post: the title is empty")
    found = re.fullmatch(r"\d+", args.project.strip()) or re.search(r"/(?:project|0)/(\d+)", args.project)
    if not found:
        sys.exit(f"refusing to post: cannot read a project gid from {args.project!r}")
    project = found.group(1) if found.groups() else found.group(0)

    html_body = None
    if args.html_file:
        html_body = _asana.read_text_file(args.html_file)
        text = None
    else:
        text = _asana.read_text_file(args.text_file) if args.text_file else args.text
    if _asana.is_empty_body(html_body) if html_body is not None else not text.strip():
        sys.exit("refusing to post: the status update is empty")

    data = {"parent": project, "status_type": args.status, "title": title}
    if html_body is not None:
        bad = _bad_tags(html_body)
        if bad:
            sys.exit("refusing to post: a status update takes only <strong> <em> <ul> <ol> <li> <a> "
                     "(<hr> makes Asana store the whole update as escaped text); found "
                     + ", ".join(f"<{t}>" for t in bad))
        try:
            data["html_text"] = _asana.wrap_body(html_body)
        except ValueError as exc:
            sys.exit(f"refusing to post: {exc}")
    else:
        data["text"] = text.strip()
    body_for_compare = data.get("html_text") or data["text"]

    def _token():
        try:
            return _asana.fetch_token(**token_kwargs)
        except subprocess.CalledProcessError as exc:
            sys.exit(f"nothing posted: could not read secret "
                     f"{token_kwargs.get('secret_name', 'default')!r}: {(exc.stderr or '').strip() or exc}")

    if args.dry_run:
        try:
            token = _asana.fetch_token(**token_kwargs)
        except (subprocess.CalledProcessError, SystemExit, OSError) as exc:
            token = None
            print(f"Author line: unknown (could not read the token: {exc})")
        if token is not None:
            _mark(data, token)
            body = data.get("html_text") or data["text"]
            print(f"Author line: {'added' if 'Written by Claude' in body[:300] else 'none (agent account or not configured)'}")
        print(f"Project: {project}")
        print(f"Title: {title}")
        print(f"Status: {args.status}")
        print(json.dumps({"data": data}, indent=2))
        print("Duplicate check: not run in a dry run")
        return 0

    _asana.write_gate(args)
    token = _token()

    # Never post blind: a failed read stops the run. The ids seen now tell a new post from an old one later.
    try:
        before = _recent(project, token)
    except Exception as exc:
        sys.exit(f"nothing posted: could not read the recent status updates of project {project}: "
                 f"{type(exc).__name__}: {exc}")
    before_gids = {r.get("gid") for r in before}
    twins = [r for r in before if _is_recent(r) and _same(r, title, body_for_compare, html_body is not None)]
    if twins and not args.allow_duplicate:
        sys.exit(f"refusing to post: status update {twins[0].get('gid')} on project {project} has the same "
                 "title and text, posted in the last 24 hours (--allow-duplicate to post anyway)")

    _mark(data, token)
    write_error = None
    gid = None
    try:
        gid = _asana.request("POST", "/status_updates", token, data={"data": data})["data"]["gid"]
    except Exception as exc:  # the POST may or may not have landed: the list decides
        write_error = f"{type(exc).__name__}: {exc}"

    if gid is None:
        try:
            after = _recent(project, token)
        except Exception as exc:
            sys.exit(f"UNCERTAIN: the POST to project {project} failed ({write_error}) and the list could not "
                     f"be read ({type(exc).__name__}); check its Progress tab before running again")
        landed = [r for r in after if r.get("gid") not in before_gids and _same(r, title, body_for_compare, html_body is not None)]
        if not landed:
            sys.exit(f"FAILED: the POST to project {project} failed ({write_error}) and no new status update "
                     "with this title and text is there; safe to run again")
        gid = landed[0]["gid"]
        print(f"NOTE: the POST response was lost ({write_error}) but status update {gid} landed",
              file=sys.stderr)

    try:
        back = _asana.request("GET", f"/status_updates/{gid}", token,
                              params={"opt_fields": READ_FIELDS})["data"]
    except Exception as exc:
        sys.exit(f"UNCERTAIN: status update {gid} on project {project} was posted but the read-back failed "
                 f"({type(exc).__name__}); read it before running again")
    problems = []
    if (back.get("title") or "").strip() != title:
        problems.append(f"title reads {back.get('title')!r}")
    if back.get("status_type") != args.status:
        problems.append(f"status_type reads {back.get('status_type')!r}, not {args.status}")
    sent, got = _key(body_for_compare, html_body is not None), _key(back.get("text"))
    # Plain text must come back exactly (1,000 is not 1,000,000). An HTML body is only required to be
    # contained: Asana writes its own plain rendering of lists and links into `text`.
    if (sent not in got) if html_body is not None else (sent != got):
        problems.append("the text in the read-back differs")
    # Only an HTML body can come back as escaped markup; a plain text "a < b" is rightly stored as &lt;.
    if html_body is not None and "&lt;" in (back.get("html_text") or "") and "&lt;" not in body_for_compare:
        problems.append("html_text holds escaped markup (&lt;)")
    if problems:
        sys.exit(f"FAILED: status update {gid} on project {project} differs after the write: "
                 + "; ".join(problems))
    print(f"Posted status update {gid} {back.get('permalink_url') or f'https://app.asana.com/0/{project}/progress'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
