#!/usr/bin/env python3
"""Rename an option of an enum or multi-enum custom field (for example the App Repository "⚙️ App Type").

    rename_enum_option.py <field_gid> --from "Old Name" --to "New Name" [--dry-run]

It reads the field first (a dry run reads too: a read is safe) and prints the options. Exactly one
option must be named --from, and it must be enabled (a disabled one: enable it in Asana first). When
an enabled option is already named --to and none is named --from, the rename is already done: it
prints OPTION_GID=<gid> and exits 0, so running the line again is safe. When both names exist it
refuses and changes nothing. Then it renames the option (PUT /enum_options/<gid>) and reads the
field again: the option with that SAME gid must now be enabled and named --to, and no option may be
named --from, or it prints FAILED and exits 1. A lost response can still have landed, so the
read-back decides. It prints OPTION_GID=<gid>. Refusals (a non-enum field, a missing, repeated or
disabled --from, both names present) exit 2 with nothing written.

Renaming keeps the option gid, so every task that holds the option keeps it and just shows the new
name. A field option is a workspace setting shared by every project that uses the field, so the
owner's go names the change. It carries no author line.
"""

import argparse
import json
import sys

import _asana
from _asana import add_token_args, fetch_token, request, token_request
from add_enum_option import read_field


def refuse(message):
    print(f"REFUSED: {message}; nothing changed", file=sys.stderr)
    sys.exit(2)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("field")
    p.add_argument("--from", dest="old", required=True, help="the option's current name")
    p.add_argument("--to", dest="new", required=True, help="the option's new name")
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
    token_kwargs = token_request(args)

    token = fetch_token(**token_kwargs)
    try:
        field_name, options = read_field(args.field, token)
    except ValueError as e:
        refuse(str(e))
    print(f"field: {field_name}; options before: {[o['name'] for o in options]}")
    olds = [o for o in options if o["name"] == old]
    news = [o for o in options if o["name"] == new]  # enabled or disabled: either one clashes
    if news:
        if olds:
            state = "" if all(o.get("enabled") for o in news) else " (one is disabled)"
            refuse(f"both {old!r} and {new!r} exist{state}")
        if len(news) == 1 and news[0].get("enabled"):
            print(f"already renamed: OPTION_GID={news[0]['gid']}")
            return
        refuse(f"{new!r} exists but is disabled or repeated, and no {old!r} is left; check the field in Asana")
    if len(olds) != 1:
        refuse(f"--from {old!r} matches {len(olds)} options")
    target = olds[0]
    if not target.get("enabled"):
        refuse(f"option {old!r} (gid {target['gid']}) is disabled; enable it in Asana first")
    gid = target["gid"]
    body = {"data": {"name": new}}

    if args.dry_run:
        print(f"OPTION_GID={gid}")
        print(f"PUT /enum_options/{gid}")
        print(json.dumps(body, indent=2))
        return

    _asana.write_gate(args)
    try:
        request("PUT", f"/enum_options/{gid}", token, data=body)
    except Exception as e:  # the read-back decides: a lost response can still have landed
        print(f"write raised {e.__class__.__name__}; checking the field", file=sys.stderr)
    _, options = read_field(args.field, token)
    print(f"options after: {[o['name'] for o in options]}")
    renamed = [o for o in options if o["gid"] == gid and o["name"] == new and o.get("enabled")]
    left = [o for o in options if o["name"] == old]
    clash = [o for o in options if o["name"] == new and o["gid"] != gid]
    if len(renamed) != 1 or left or clash:
        print(f"FAILED: want option {gid} enabled and named {new!r} and none named {old!r}; "
              f"found {len(renamed)} renamed, {len(left)} still old", file=sys.stderr)
        sys.exit(1)
    print(f"OPTION_GID={gid}")


if __name__ == "__main__":
    main()
