#!/usr/bin/env python3
"""Create a custom field (when it does not exist) and attach it to a project, safely to re-run.

    create_custom_field.py --project <gid> --name "Risk" --type enum --option High --option Low
                           [--precision N] [--description TEXT] [--insert-after-field <gid>] [--dry-run]

Steps: read the project (for its workspace); read its custom field settings. A field with exactly
this name already on the project is a no-op (ALREADY_ON_PROJECT and FIELD_GID, exit 0) when its type,
enum options (enabled) and number precision match; a difference exits 2. Else look for a workspace
field with exactly this name (case-sensitive): one of the same shape is reused (REUSE), a different
type, options or precision, or several matches, exit 2 with nothing written. Else create it.
Then attach it to the project, then read the project's settings back: exactly one setting must hold
the field gid and name, with the requested type, precision and (enum types) exactly the requested
enabled options, or it prints FAILED and exits 1. Success prints OK and FIELD_GID=<gid>.

--insert-after-field names a field that must already be on the project; the script maps it to its
project setting gid (the API wants that) and refuses, before any write, when it is not there.

An attach that raises is not trusted either way: the read-back decides. A field that is not attached
prints PARTIAL and exits 1; run the line again and it reuses the field. A lost response to the create
is checked by reading the workspace fields again. A read that fails prints UNKNOWN and exits 1.
--dry-run does the reads and prints the planned bodies; it writes nothing.

A field is a workspace setting and carries no task text, so it has no author line. A new field
changes the project for everyone, so the owner's go names it.
"""

import argparse
import json
import sys

import _asana
from _asana import add_token_args, fetch_token, request, token_request

TYPES = ("text", "number", "date", "enum", "multi_enum")
ENUM_TYPES = ("enum", "multi_enum")
FIELD_OPTS = "name,resource_subtype,precision,enum_options.name,enum_options.enabled"
SETTING_OPTS = "gid,custom_field.gid," + ",".join("custom_field." + f for f in FIELD_OPTS.split(","))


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


def project_settings(project, token):
    """The project's settings as (setting gid, field). insert_after wants the SETTING gid."""
    rows = get_all(f"/projects/{project}/custom_field_settings", token, SETTING_OPTS)
    return [(r.get("gid"), r["custom_field"]) for r in rows if r.get("custom_field")]


def workspace_fields(workspace, name, token):
    rows = get_all(f"/workspaces/{workspace}/custom_fields", token, "gid," + FIELD_OPTS)
    return [r for r in rows if r.get("name") == name]


def enabled_names(field):
    return sorted(o["name"] for o in (field.get("enum_options") or []) if o.get("enabled", True))


def shape_problems(field, type_, options, precision):
    """How an existing field differs from the request (type, enum options, number precision)."""
    problems = []
    if field.get("resource_subtype") != type_:
        problems.append(f"type is {field.get('resource_subtype')!r}, want {type_!r}")
    if type_ in ENUM_TYPES and enabled_names(field) != sorted(options):
        problems.append(f"enabled options are {enabled_names(field)}, want {sorted(options)}")
    if type_ == "number" and field.get("precision") != precision:
        problems.append(f"precision is {field.get('precision')!r}, want {precision}")
    return problems


def refuse(message):
    print(f"REFUSED: {message}; nothing written", file=sys.stderr)
    sys.exit(2)


def unknown(gid):
    print(f"UNKNOWN field_gid={gid or 'none'}: could not read back; check the project before re-running",
          file=sys.stderr)
    sys.exit(1)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--project", required=True, help="project gid to attach the field to")
    p.add_argument("--name", required=True, help="the field's name (exact, case-sensitive)")
    p.add_argument("--type", required=True, choices=TYPES)
    p.add_argument("--option", action="append", default=[], help="enum option name (repeatable; enum types only)")
    p.add_argument("--precision", type=int, help="decimal places (number only; default 0)")
    p.add_argument("--description", help="field description (an empty string counts as not given)")
    p.add_argument("--insert-after-field", metavar="FIELD_GID",
                   help="put it after this field on the project (the field must already be on the project)")
    p.add_argument("--dry-run", action="store_true")
    add_token_args(p)
    _asana.add_approved_arg(p)
    args = p.parse_args()

    for flag, value in (("--project", args.project), ("--insert-after-field", args.insert_after_field)):
        if value is not None and not (value.isascii() and value.isdigit()):
            p.error(f"bad {flag}: {value!r} (want a numeric gid)")
    name = args.name.strip()
    if not name:
        p.error("--name is empty")
    options = [o.strip() for o in args.option]
    if args.type in ENUM_TYPES:
        if not options or not all(options):
            p.error(f"--type {args.type} needs at least one non-empty --option")
        if len(set(options)) != len(options):
            p.error("--option names must be unique")
    elif options:
        p.error(f"--option is only for enum and multi_enum, not {args.type}")
    if args.precision is not None:
        if args.type != "number":
            p.error("--precision is only for --type number")
        if not 0 <= args.precision <= 6:
            p.error("--precision must be 0 to 6")
    precision = args.precision or 0
    token_kwargs = token_request(args)
    token = fetch_token(**token_kwargs)

    project = request("GET", f"/projects/{args.project}", token,
                      params={"opt_fields": "workspace.gid,name"})
    project = project.get("data", project)
    workspace = project["workspace"]["gid"]
    print(f"project: {project.get('name')!r}; workspace {workspace}")

    # Step 2: already on the project?
    settings = project_settings(args.project, token)
    on_project = [f for _, f in settings if f.get("name") == name]
    if on_project:
        found = on_project[0]
        if len(on_project) > 1:
            refuse(f"{len(on_project)} fields named {name!r} are already on the project")
        problems = shape_problems(found, args.type, options, precision)
        if problems:
            hint = "; change options with add_enum_option.py or rename_enum_option.py" if args.type in ENUM_TYPES else ""
            refuse(f"field {found['gid']} named {name!r} is already on the project but "
                   + "; ".join(problems) + hint)
        print(f"ALREADY_ON_PROJECT field_gid={found['gid']} type={found.get('resource_subtype')}")
        print(f"FIELD_GID={found['gid']}")
        return

    # insert_after takes a custom_field_setting gid, so map the field gid before any write.
    insert_after = None
    if args.insert_after_field:
        insert_after = next((sg for sg, f in settings if f.get("gid") == args.insert_after_field), None)
        if not insert_after:
            refuse(f"--insert-after-field {args.insert_after_field} is not a field on the project")

    # Step 3: a workspace field with this name?
    same_name = workspace_fields(workspace, name, token)
    if len(same_name) > 1:
        refuse(f"{len(same_name)} workspace fields are named {name!r} "
               f"({', '.join(f['gid'] for f in same_name)})")
    reuse = same_name[0] if same_name else None
    if reuse:
        problems = shape_problems(reuse, args.type, options, precision)
        if problems:
            hint = "; add or rename options with add_enum_option.py first" if args.type in ENUM_TYPES else ""
            refuse(f"workspace field {reuse['gid']} named {name!r}: " + "; ".join(problems) + hint)

    create_body = {"data": {"workspace": workspace, "name": name, "resource_subtype": args.type}}
    if args.type == "number":
        create_body["data"]["precision"] = precision
    if args.type in ENUM_TYPES:
        create_body["data"]["enum_options"] = [{"name": o} for o in options]
    if args.description:
        create_body["data"]["description"] = args.description

    def attach_body(gid):
        body = {"data": {"custom_field": gid, "is_important": True}}
        if insert_after:
            body["data"]["insert_after"] = insert_after
        return body

    if args.dry_run:
        if reuse:
            print(f"REUSE field_gid={reuse['gid']} (dry run: no create)")
        else:
            print("POST /custom_fields")
            print(json.dumps(create_body, indent=2))
        gid = reuse["gid"] if reuse else "<new field gid>"
        print(f"POST /projects/{args.project}/addCustomFieldSetting")
        print(json.dumps(attach_body(gid), indent=2))
        return

    _asana.write_gate(args)
    created_here = False
    if reuse:
        gid = reuse["gid"]
        print(f"REUSE field_gid={gid}")
    else:
        try:
            gid = request("POST", "/custom_fields", token, data=create_body)["data"]["gid"]
            created_here = True
            print(f"created field_gid={gid}")
        except Exception as e:  # a lost response can still have landed: read the workspace again
            print(f"create raised {e.__class__.__name__}; checking the workspace", file=sys.stderr)
            try:
                again = workspace_fields(workspace, name, token)
            except Exception as e2:
                print(f"read raised {e2.__class__.__name__}: {e2}", file=sys.stderr)
                unknown(None)
            if len(again) != 1:
                print(f"FAILED: create did not confirm; {len(again)} workspace fields named {name!r}",
                      file=sys.stderr)
                sys.exit(1)
            gid = again[0]["gid"]
            problems = shape_problems(again[0], args.type, options, precision)
            if problems:
                print(f"FAILED field_gid={gid}: found by name after a lost create but "
                      + "; ".join(problems), file=sys.stderr)
                sys.exit(1)
            created_here = True
            print(f"Reconciled: field exists field_gid={gid}")

    attach_error = None
    try:
        request("POST", f"/projects/{args.project}/addCustomFieldSetting", token, data=attach_body(gid))
    except Exception as e:  # the read-back decides: a lost response can still have landed
        attach_error = e
        print(f"attach raised {e.__class__.__name__}: {e}; checking the project", file=sys.stderr)

    # Step 6: the read-back decides.
    try:
        match = [f for _, f in project_settings(args.project, token) if f.get("gid") == gid]
    except Exception as e:
        print(f"read-back raised {e.__class__.__name__}: {e}", file=sys.stderr)
        unknown(gid)
    if attach_error is not None and not match:
        made = "created but " if created_here else ""
        print(f"PARTIAL field_gid={gid} {made}not attached: re-run to attach")
        sys.exit(1)
    problems = []
    if len(match) != 1:
        problems.append(f"want exactly one setting for field {gid} on the project, found {len(match)}")
    else:
        got = match[0]
        if got.get("name") != name:
            problems.append(f"name is {got.get('name')!r}")
        problems += shape_problems(got, args.type, options, precision)
    if problems:
        print(f"FAILED field_gid={gid}: " + "; ".join(problems), file=sys.stderr)
        sys.exit(1)
    print(f"OK field_gid={gid}")
    print(f"FIELD_GID={gid}")


if __name__ == "__main__":
    main()
