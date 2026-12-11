#!/usr/bin/env python3
"""Rename a custom field (the field itself, not one of its options).

    rename_custom_field.py <field_gid> --from "Old Name" --to "New Name" [--dry-run]

It reads the field first (a dry run reads too: a read is safe). The field's current name must equal
--from. When it already equals --to, the rename is done: it prints FIELD_GID=<gid> and exits 0, so
running the line again is safe. A field Asana made (created_by is null) refuses, because Asana
refuses rename on its own fields. Then it renames the field (PUT /custom_fields/<gid>, body with the
name only) and reads it again: the name must now equal --to, or it prints FAILED and exits 1. A lost
response can still have landed, so the read-back decides. Refusals (a name that is neither --from
nor --to, an Asana-made field) exit 2 with nothing written.

Renaming keeps the field gid, so every task value, rule and script that uses the gid keeps working;
only code that matches the field by NAME breaks, so search for the old name before you run it. A
field is a workspace setting that every project using it shows, so the owner's go names the change.
It carries no author line.
"""

import argparse
import json
import sys

import _asana
from _asana import add_token_args, fetch_token, request, token_request

FIELDS = "name,resource_subtype,created_by,is_global_to_workspace"


def refuse(message):
    print(f"REFUSED: {message}; nothing changed", file=sys.stderr)
    sys.exit(2)


def read_field(gid, token):
    data = request("GET", f"/custom_fields/{gid}", token, params={"opt_fields": FIELDS})
    return data.get("data", data)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("field")
    p.add_argument("--from", dest="old", required=True, help="the field's current name")
    p.add_argument("--to", dest="new", required=True, help="the field's new name")
    p.add_argument("--dry-run", action="store_true")
    add_token_args(p)
    _asana.add_approved_arg(p)
    args = p.parse_args()
    if not (args.field.isascii() and args.field.isdigit()):
        p.error(f"bad field: {args.field!r} (want a numeric custom field gid)")
    old, new = args.old.strip(), args.new.strip()
    if not old or not new:
        p.error("--from and --to must not be empty")
    if old == new:
        p.error("--from and --to are the same name")
    token = fetch_token(**token_request(args))

    field = read_field(args.field, token)
    name = field.get("name")
    print(f"field {args.field}: {name!r} ({field.get('resource_subtype')}, "
          f"global={field.get('is_global_to_workspace')})")
    if name == new:
        print(f"already renamed: FIELD_GID={args.field}")
        return
    if name != old:
        refuse(f"the field is named {name!r}, not {old!r}")
    if not field.get("created_by"):
        refuse("Asana made this field (created_by is null) and refuses to rename it")
    body = {"data": {"name": new}}

    if args.dry_run:
        print(f"FIELD_GID={args.field}")
        print(f"PUT /custom_fields/{args.field}")
        print(json.dumps(body, indent=2))
        return

    _asana.write_gate(args)
    try:
        request("PUT", f"/custom_fields/{args.field}", token, data=body)
    except Exception as e:  # the read-back decides: a lost response can still have landed
        print(f"write raised {e.__class__.__name__}; checking the field", file=sys.stderr)
    after = read_field(args.field, token).get("name")
    print(f"name after: {after!r}")
    if after != new:
        print(f"FAILED: want the field named {new!r}, found {after!r}", file=sys.stderr)
        sys.exit(1)
    print(f"FIELD_GID={args.field}")


if __name__ == "__main__":
    main()
