#!/usr/bin/env python3
"""Add a section to a project board (for example "🎓 Courses").

    create_section.py <project_gid> --name "🎓 Courses" [--after <existing section name>] [--dry-run]

It reads the project's sections first and changes nothing when a section with that exact name
already exists (it prints that section's gid). Otherwise it adds the section, after the named
section when --after is given (else at the end), then reads the sections again: exactly one
section with the name must be there, or it prints FAILED and exits 1. A lost response can still
have landed, so the read-back decides, and running the line again is safe. It prints the section's
gid as SECTION_GID=<gid>. An --after that matches no section, or several, exits 2 with nothing added.

A section is a board setting, not task text: it carries no author line. Board rules can fire on a
new section (a rule that triggers when a task moves into a section, or when a section is added),
so name the change in the owner's go.
"""

import argparse
import json
import sys

import _asana
from _asana import add_token_args, fetch_token, request, token_request


def read_sections(project, token):
    """Every section of the project, across all pages (a project can hold more than 100)."""
    params = {"opt_fields": "name", "limit": 100}
    rows = []
    while True:
        data = request("GET", f"/projects/{project}/sections", token, params=dict(params))
        if not isinstance(data, dict):
            return rows + list(data or [])
        rows.extend(data.get("data") or [])
        next_page = data.get("next_page")
        if not next_page:
            return rows
        params["offset"] = next_page["offset"]


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("project")
    p.add_argument("--name", required=True, help="the new section's name")
    p.add_argument("--after", help="put it after the section with this name")
    p.add_argument("--dry-run", action="store_true")
    add_token_args(p)
    _asana.add_approved_arg(p)
    args = p.parse_args()
    if not (args.project.isascii() and args.project.isdigit()):
        p.error(f"bad project: {args.project!r} (want a numeric project gid)")
    name = args.name.strip()
    if not name:
        p.error("--name is empty")
    token_kwargs = token_request(args)

    if args.dry_run:
        body = {"data": {"name": name}}
        if args.after:
            body["after_name"] = args.after
        print(json.dumps(body, indent=2))
        return

    _asana.write_gate(args)
    token = fetch_token(**token_kwargs)
    sections = read_sections(args.project, token)
    print(f"sections before: {[s['name'] for s in sections]}")
    same = [s for s in sections if s["name"] == name]
    if same:
        print(f"already present: SECTION_GID={same[0]['gid']}")
        return
    body = {"data": {"name": name}}
    if args.after:
        after = [s for s in sections if s["name"] == args.after]
        if len(after) != 1:
            print(f"REFUSED: --after {args.after!r} matches {len(after)} sections; nothing added", file=sys.stderr)
            sys.exit(2)
        body["data"]["insert_after"] = after[0]["gid"]
    try:
        request("POST", f"/projects/{args.project}/sections", token, data=body)
    except Exception as e:  # the read-back decides: a lost response can still have landed
        print(f"write raised {e.__class__.__name__}; checking the sections", file=sys.stderr)
    sections = read_sections(args.project, token)
    match = [s for s in sections if s["name"] == name]
    print(f"sections after: {[s['name'] for s in sections]}")
    if len(match) != 1:
        print(f"FAILED: want exactly one {name!r} section, found {len(match)}", file=sys.stderr)
        sys.exit(1)
    print(f"SECTION_GID={match[0]['gid']}")


if __name__ == "__main__":
    main()
