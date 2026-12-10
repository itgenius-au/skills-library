#!/usr/bin/env python3
"""Retire a replaced custom field the house way: detach it from projects and keep it. Never delete.

    retire_custom_field.py <field_gid> --project <gid> [--project <gid> ...] [--mark]
                           [--expect-name "<current name>"] [--allow-values] [--dry-run]

Steps (a dry run does all the reads and prints the planned writes; it writes nothing):
1. Read the field (name, type, created_by). --expect-name must equal the current name, ignoring an
   existing "[Archiving] " prefix, or it exits 2. --mark renames the field to "[Archiving] <name>"
   (a clear marker for a replaced field); an existing prefix counts in any letter case. An
   Asana-created field (created_by null) makes --mark exit 2, because Asana
   refuses rename and delete on Asana-created fields. Detach-only still works for it.
2. Read each project's custom field settings. A project that no longer lists the field prints
   ALREADY_DETACHED and is left alone.
3. Value guard: unless --allow-values, read every task of each still-attached project, and every
   subtask under them at any depth, and refuse (exit 2, nothing written) when any of them holds a
   value in this field. Detaching keeps the values on the tasks but hides them, so migrate the data
   first. Up to 10 task gids are listed.
4. Writes, in this order: the rename (--mark, name only), then removeCustomFieldSetting per project.
5. Read back (it prints "detached: project X" only for a project the read-back shows detached): with --mark the name must carry the prefix, and no project may still list the field,
   or it prints FAILED and exits 1. A read that fails prints UNKNOWN and exits 1. Success prints OK
   and FIELD_GID=<gid>. A write that raises is never retried: the read-back decides (a lost response
   can still have landed). A re-run after success changes nothing.

There is no DELETE call in this script, on purpose. A field is a workspace setting shared by every
project that uses it, so the owner's go names the retirement. It carries no author line.
"""

import argparse
import json
import sys

import _asana
from _asana import add_token_args, fetch_token, request, token_request

PREFIX = "[Archiving] "
MAX_LISTED = 10


def get_all(path, token, opt_fields):
    """All rows of a list endpoint. Uses this module's request so a test can fake it."""
    params = {"opt_fields": opt_fields, "limit": 100}
    rows = []
    while True:
        response = request("GET", path, token, params=dict(params))
        rows.extend(response["data"])
        next_page = response.get("next_page")
        if not next_page:
            return rows
        params["offset"] = next_page["offset"]


def attached(project, field_gid, token):
    rows = get_all(f"/projects/{project}/custom_field_settings", token, "custom_field.gid")
    return any((r.get("custom_field") or {}).get("gid") == field_gid for r in rows)


def read_field(gid, token):
    response = request("GET", f"/custom_fields/{gid}", token,
                       params={"opt_fields": "name,resource_subtype,created_by"})
    return response.get("data", response)


def tasks_with_value(project, field_gid, token):
    """Gids of the project's tasks, and of their subtasks at any depth, that hold a non-empty value in the
    field. A subtask that is not itself in the project still shows the project's fields, and a detach
    hides its value too, so the walk follows /tasks/{gid}/subtasks (one read per task)."""
    fields = "custom_fields.gid,custom_fields.display_value"
    queue = get_all(f"/projects/{project}/tasks", token, fields)
    found, seen = [], set()
    while queue:
        task = queue.pop(0)
        if task["gid"] in seen:
            continue
        seen.add(task["gid"])
        for cf in task.get("custom_fields") or []:
            if cf.get("gid") == field_gid and cf.get("display_value") not in (None, ""):
                found.append(task["gid"])
        queue.extend(get_all(f"/tasks/{task['gid']}/subtasks", token, fields))
    return found


def has_prefix(name):
    """True when the name already carries the marker, in any letter case ("[archiving] X" counts).
    A rename still writes the canonical PREFIX."""
    return name[:len(PREFIX)].lower() == PREFIX.lower()


def refuse(message):
    print(f"REFUSED: {message}; nothing written", file=sys.stderr)
    sys.exit(2)


def unknown(gid, why):
    print(f"UNKNOWN field_gid={gid}: {why}; check the field and projects before re-running", file=sys.stderr)
    sys.exit(1)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("field", help="the custom field gid")
    p.add_argument("--project", action="append", required=True, default=[],
                   help="project gid to detach the field from (repeatable)")
    p.add_argument("--mark", action="store_true", help='rename the field to "[Archiving] <name>"')
    p.add_argument("--expect-name", help="the field's current name (a safety check against a wrong gid)")
    p.add_argument("--allow-values", action="store_true",
                   help="detach even when tasks hold a value in the field (the values are hidden, not deleted)")
    p.add_argument("--dry-run", action="store_true")
    add_token_args(p)
    _asana.add_approved_arg(p)
    args = p.parse_args()

    for flag, value in [("field", args.field)] + [("--project", x) for x in args.project]:
        if not (value.isascii() and value.isdigit()):
            p.error(f"bad {flag}: {value!r} (want a numeric gid)")
    projects = list(dict.fromkeys(args.project))
    gid = args.field
    token_kwargs = token_request(args)
    token = fetch_token(**token_kwargs)

    # Step 1: the field.
    field = read_field(gid, token)
    name = field.get("name") or ""
    is_marked = has_prefix(name)
    # Strip both sides: a stored name with a trailing space must still match.
    bare = (name[len(PREFIX):] if is_marked else name).strip()
    print(f"field: {name!r} type={field.get('resource_subtype')} "
          f"created_by={(field.get('created_by') or {}).get('gid')}")
    if args.expect_name is not None:
        expected = args.expect_name.strip()
        if has_prefix(expected):
            expected = expected[len(PREFIX):].strip()
        if expected != bare:
            refuse(f"field {gid} is named {name!r}, not {args.expect_name!r}")
    rename = args.mark and not is_marked
    if rename and not field.get("created_by"):
        refuse(f"field {gid} was created by Asana (created_by is null) and Asana refuses to rename it; "
               "run again without --mark to detach only")
    if args.mark and is_marked:
        print("already marked")

    # Step 2: where is it still attached?
    todo = []
    for project in projects:
        if attached(project, gid, token):
            todo.append(project)
        else:
            print(f"ALREADY_DETACHED project={project}")

    # Step 3: value guard. A detached field hides its values, so the default is to stop.
    if not args.allow_values:
        for project in todo:
            held = tasks_with_value(project, gid, token)
            if held:
                refuse(f"{len(held)} task(s) in project {project} hold a value in field {gid} "
                       f"(first {min(len(held), MAX_LISTED)}: {', '.join(held[:MAX_LISTED])}); "
                       "migrate the data first, or pass --allow-values")

    rename_body = {"data": {"name": PREFIX + name}}
    if args.dry_run:
        if rename:
            print(f"PUT /custom_fields/{gid}")
            print(json.dumps(rename_body, indent=2))
        for project in todo:
            print(f"POST /projects/{project}/removeCustomFieldSetting")
            print(json.dumps({"data": {"custom_field": gid}}, indent=2))
        return

    _asana.write_gate(args)
    # Step 4: writes. Never retried: the read-back decides.
    if rename:
        try:
            request("PUT", f"/custom_fields/{gid}", token, data=rename_body)
        except Exception as e:
            print(f"rename raised {e.__class__.__name__}: {e}; checking the field", file=sys.stderr)
        try:
            now = read_field(gid, token).get("name") or ""
        except Exception as e:
            print(f"read-back raised {e.__class__.__name__}: {e}", file=sys.stderr)
            unknown(gid, "could not read the field after the rename; no project was detached")
        if not has_prefix(now):
            print(f"FAILED field_gid={gid}: name is {now!r} after the rename; no project was detached",
                  file=sys.stderr)
            sys.exit(1)
        print(f"marked: {now!r}")
    for project in todo:
        try:
            request("POST", f"/projects/{project}/removeCustomFieldSetting", token,
                    data={"data": {"custom_field": gid}})
            # Only a request: the read-back below decides whether it landed.
            print(f"detach requested for project {project}")
        except Exception as e:
            print(f"detach raised {e.__class__.__name__}: {e}; the read-back decides", file=sys.stderr)

    # Step 5: read back.
    problems = []
    try:
        if args.mark and not has_prefix(read_field(gid, token).get("name") or ""):
            problems.append("field name does not carry the prefix")
        for project in projects:
            if attached(project, gid, token):
                problems.append(f"project {project} still lists the field")
            elif project in todo:
                print(f"detached: project {project}")
    except Exception as e:
        print(f"read-back raised {e.__class__.__name__}: {e}", file=sys.stderr)
        unknown(gid, "could not read back")
    if problems:
        print(f"FAILED field_gid={gid}: " + "; ".join(problems), file=sys.stderr)
        sys.exit(1)
    print(f"OK field_gid={gid}")
    print(f"FIELD_GID={gid}")


if __name__ == "__main__":
    main()
