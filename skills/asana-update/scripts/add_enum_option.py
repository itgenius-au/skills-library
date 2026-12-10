#!/usr/bin/env python3
"""Add an option to an enum or multi-enum custom field (for example the App Repository "⚙️ App Type").

    add_enum_option.py <field_gid> --name "Job Agent" [--after <option name>] [--dry-run]

It reads the field first and changes nothing when an option with that name already exists
(enabled or not: a disabled one is reported, never duplicated). Otherwise it adds the option,
enabled, after the named option when --after is given (else at the end; the place is a hint the
read-back does not check), then reads the field
again: exactly one enabled option with the name must be there, or it prints FAILED and exits 1.
A lost response can still have landed, so the read-back decides, and running the line again is
safe. It prints the new option's gid as OPTION_GID=<gid>.

A field option is a workspace setting, not task text: it carries no author line. Changing a
field's options affects every project that uses the field, so name the change in the owner's go.
"""

import argparse
import json
import sys

import _asana
from _asana import add_token_args, fetch_token, request, token_request

FIELDS = "name,resource_subtype,enum_options.gid,enum_options.name,enum_options.enabled"


def read_field(gid, token):
    data = request("GET", f"/custom_fields/{gid}", token, params={"opt_fields": FIELDS})
    data = data.get("data", data)
    if data.get("resource_subtype") not in ("enum", "multi_enum"):
        raise ValueError(f"field {gid} ({data.get('name')!r}) is not an enum or multi-enum field")
    return data["name"], data.get("enum_options") or []


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("field")
    p.add_argument("--name", required=True, help="the new option's name")
    p.add_argument("--after", help="put it after the option with this name")
    p.add_argument("--dry-run", action="store_true")
    add_token_args(p)
    _asana.add_approved_arg(p)
    args = p.parse_args()
    if not (args.field.isascii() and args.field.isdigit()):
        p.error(f"bad field: {args.field!r} (want a numeric custom field gid)")
    name = args.name.strip()
    if not name:
        p.error("--name is empty")
    token_kwargs = token_request(args)

    if args.dry_run:
        body = {"data": {"name": name, "enabled": True}}
        if args.after:
            body["after_name"] = args.after
        print(json.dumps(body, indent=2))
        return

    _asana.write_gate(args)
    token = fetch_token(**token_kwargs)
    try:
        field_name, options = read_field(args.field, token)
    except ValueError as e:
        print(f"REFUSED: {e}", file=sys.stderr)
        sys.exit(2)
    print(f"field: {field_name}; options before: {[o['name'] for o in options]}")
    same = [o for o in options if o["name"] == name]
    if same:
        state = "enabled" if same[0].get("enabled") else "DISABLED (enable it in Asana; nothing added)"
        print(f"already present, {state}: OPTION_GID={same[0]['gid']}")
        if not same[0].get("enabled"):
            sys.exit(1)
        return
    body = {"data": {"name": name, "enabled": True}}
    if args.after:
        after = [o for o in options if o["name"] == args.after]
        if len(after) != 1:
            print(f"REFUSED: --after {args.after!r} matches {len(after)} options; nothing added", file=sys.stderr)
            sys.exit(2)
        body["data"]["insert_after"] = after[0]["gid"]
    try:
        request("POST", f"/custom_fields/{args.field}/enum_options", token, data=body)
    except Exception as e:  # the read-back decides: a lost response can still have landed
        print(f"write raised {e.__class__.__name__}; checking the field", file=sys.stderr)
    _, options = read_field(args.field, token)
    match = [o for o in options if o["name"] == name and o.get("enabled")]
    print(f"options after: {[o['name'] for o in options]}")
    if len(match) != 1:
        print(f"FAILED: want exactly one enabled {name!r} option, found {len(match)}", file=sys.stderr)
        sys.exit(1)
    print(f"OPTION_GID={match[0]['gid']}")


if __name__ == "__main__":
    main()
