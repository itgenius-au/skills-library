#!/usr/bin/env python3
"""Add one user to one Asana project at an access level, or change their level.

    add_project_member.py --project <gid> --user <gid|email> --access editor|commenter|viewer [--dry-run]

Steps: read the project's memberships for that user; if they already hold the
level, write nothing; if they are a member at another level, PUT the new level
on that membership; otherwise POST a new membership. Then read the membership
back and compare.

Output and exit codes:
  ALREADY <level>              0  the user already holds the level; nothing written
  ADDED <name> <level>         0  created and read back
  UPDATED <name> <level>       0  level changed and read back
  FAILED ...                   1  the write failed, or the read-back shows another level
  UNCERTAIN ...                4  the read-back could not be done; check the project before running again
A dry run reads, prints the planned call, and writes nothing. Adding a person to
a project is an access change: draft it first.
"""

import argparse
import json
import sys

import _asana

LEVELS = ("editor", "commenter", "viewer")
FIELDS = "access_level,member.gid,member.name,parent.gid"


def _membership(project, user, token):
    """The user's membership row on the project, or None."""
    rows = _asana.request("GET", "/memberships", token,
                          params={"parent": project, "member": user, "opt_fields": FIELDS}).get("data") or []
    for row in rows:
        if (row.get("member") or {}).get("gid") == user:
            return row
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--project", required=True, help="project gid")
    parser.add_argument("--user", required=True, help="user gid or email")
    parser.add_argument("--access", required=True, choices=LEVELS, help="access level")
    parser.add_argument("--dry-run", action="store_true", help="read and check only; write nothing")
    _asana.add_token_args(parser)
    _asana.add_approved_arg(parser)
    args = parser.parse_args(argv)

    token = _asana.fetch_token(**_asana.token_request(args))
    workspace = _asana.profile_workspace(args)
    if not workspace and not args.user.strip().isdigit():
        # An email is looked up in the PROJECT's workspace (a --token-secret may reach another one).
        workspace = ((_asana.request("GET", f"/projects/{args.project}", token,
                                     params={"opt_fields": "workspace.gid"}).get("data") or {})
                     .get("workspace") or {}).get("gid") or _asana.WORKSPACE
    workspace = workspace or _asana.WORKSPACE
    user = _asana.resolve_user_gid(args.user, token, workspace)
    current = _membership(args.project, user, token)
    have = (current or {}).get("access_level")
    if have == args.access:
        print(f"ALREADY {args.access}")
        return 0

    if current:
        verb, method, path = "UPDATED", "PUT", f"/memberships/{current['gid']}"
        payload = {"data": {"access_level": args.access}}
    else:
        verb, method, path = "ADDED", "POST", "/memberships"
        payload = {"data": {"parent": args.project, "member": user, "access_level": args.access}}
    if args.dry_run:
        print(f"DRY_RUN {method} {path}" + (f" (currently {have})" if have else ""))
        print(json.dumps(payload, indent=2))
        return 0

    _asana.write_gate(args)
    write_error = None
    try:
        _asana.request(method, path, token, data=payload)
    except Exception as exc:  # the write may or may not have landed: the read-back decides
        write_error = f"{type(exc).__name__}: {exc}"

    try:
        after = _membership(args.project, user, token)
    except Exception as exc:
        print(f"UNCERTAIN: {method} {path} was sent"
              + (f" and failed ({write_error})" if write_error else "")
              + f", but the read-back failed ({type(exc).__name__}); check project {args.project} "
              "before running again")
        sys.exit(4)
    got = (after or {}).get("access_level")
    if got != args.access:
        reason = f"write failed ({write_error}); " if write_error else ""
        print(f"FAILED: {reason}read-back shows {got or 'no membership'} for user {user} on project "
              f"{args.project}, expected {args.access}")
        sys.exit(1)
    name = (after.get("member") or {}).get("name") or user
    print(f"{verb} {name} {args.access}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
