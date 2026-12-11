#!/usr/bin/env python3
"""Set custom fields on an Asana PROJECT (not a task), then read them back.

    update_project.py <project_gid_or_url> --custom-field <field_gid>=<value> [--custom-field ...] [--dry-run]
    update_project.py <project_gid_or_url> --clear-field <field_gid> [--clear-field ...] [--dry-run]
    update_project.py <project_gid_or_url> --archive [--dry-run]     # archive the whole project
    update_project.py <project_gid_or_url> --unarchive [--dry-run]   # undo an archive

Value by field type:
  date    YYYY-MM-DD (sent as {"date": "..."})
  enum    the option gid (must be an option of that field)
  number  a number
  text    the text as typed
  people  user gids, comma separated (sent as a list; it REPLACES the field's people)

--clear-field <field_gid> (repeatable) empties a date, enum, number, text or people
field (sends null; [] for a people field). A field that is already empty is skipped like any value it
already holds. A field cannot be both set and cleared in one call.

Steps: read the project's custom fields; refuse, with nothing written, a field
that is not on the project, an enum option of another field, a bad date or
number (or one with more decimals than the field keeps), or a field given twice. Fields already holding the value are skipped.
Then one PUT, and a read-back of every field written.

Output and exit codes:
  ALREADY <field names>               0  every field already holds the value; nothing written
  UPDATED <project> | <field = value>  0  written and read back
  FAILED ...                          1  the write failed, or a field reads back with another value
  UNCERTAIN ...                       4  the read-back could not run; read the project before running again
  (refusal)                           2  a bad argument; nothing written
A dry run reads, prints each field's old and new value and the payload, and
writes nothing. A project field change is a write: draft it first.

--archive / --unarchive set the project's archived flag (one PUT of
{"archived": true|false}), then read it back. Neither can be combined with a
field change. Output: ALREADY archived|unarchived (0, nothing written),
ARCHIVED|UNARCHIVED <project> (0, read back), FAILED (1), UNCERTAIN (4), with
the same meanings as above. Archiving does not complete or delete any task.
Draft it first.
"""

import argparse
import datetime
import json
import math
import re
import sys

import _asana

FIELDS = ("name,custom_fields.gid,custom_fields.name,custom_fields.resource_subtype,"
          "custom_fields.enum_value.gid,custom_fields.enum_options.gid,custom_fields.enum_options.name,"
          "custom_fields.date_value,custom_fields.number_value,custom_fields.precision,custom_fields.text_value,"
          "custom_fields.display_value,custom_fields.people_value.gid")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def refuse(message):
    """A bad argument: say why on stderr and exit 2 with nothing written."""
    print(f"REFUSED: {message}", file=sys.stderr)
    sys.exit(2)


def project_gid(value: str) -> str:
    """A bare gid, an /<ws>/project/<gid> link, or an /0/<gid>/... link; anything else is refused."""
    s = str(value).strip()
    if s.isdigit():
        return s
    if "/task/" not in s:
        m = re.search(r"/project/(\d+)", s)
        if m:
            return m.group(1)
    if "/portfolio/" not in s:
        # /0/<project>/<view>, never /0/<project>/<task> (a task link names a task, not its project)
        m = re.match(r"https?://app\.asana\.com/0/(\d{2,})(?:/(?!\d)[^/?#]*)?/?(?:[?#].*)?$", s)
        if m:
            return m.group(1)
    refuse(f"cannot read a project gid from {value!r}")


def _valid_date(raw):
    try:
        datetime.date.fromisoformat(raw)
        return True
    except ValueError:
        return False


def _read(project, token):
    return _asana.request("GET", f"/projects/{project}", token, params={"opt_fields": FIELDS}).get("data") or {}


def _current(field):
    kind = field.get("resource_subtype")
    if kind == "date":
        return ((field.get("date_value") or {}).get("date")) or None
    if kind == "enum":
        return (field.get("enum_value") or {}).get("gid")
    if kind == "number":
        return field.get("number_value")
    if kind == "people":
        return sorted(p.get("gid") for p in field.get("people_value") or [] if p.get("gid")) or None
    return field.get("text_value") or None


def _shown(field, value):
    """The value as a person reads it (enum option name, date, number)."""
    if value is None:
        return "(empty)"
    if field.get("resource_subtype") == "enum":
        for opt in field.get("enum_options") or []:
            if opt.get("gid") == value:
                return opt.get("name") or value
    if isinstance(value, list):
        return "people " + ", ".join(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


CLEARABLE = ("date", "enum", "number", "text", "people")


def _parse(pairs, fields_by_gid, project, clears=()):
    """Return {field_gid: wanted value} (compare form; None = clear) or exit 2."""
    wanted = {}
    for gid in clears:
        gid = gid.strip()
        if not gid.isdigit():
            refuse(f"--clear-field needs a numeric field gid, got {gid!r}")
        if gid in wanted:
            refuse(f"field {gid} is given twice")
        field = fields_by_gid.get(gid)
        if not field:
            refuse(f"field {gid} is not a custom field on project {project}; nothing written")
        if field.get("resource_subtype") not in CLEARABLE:
            refuse(f"{field.get('name')} is a {field.get('resource_subtype')} field; "
                   "this script clears date, enum, number, text and people only")
        wanted[gid] = None
    for pair in pairs:
        gid, sep, raw = pair.partition("=")
        gid = gid.strip()
        if not sep or not gid:
            refuse(f"--custom-field needs <field_gid>=<value>, got {pair!r}")
        if gid in wanted:
            refuse(f"field {gid} is given twice (or set and cleared)")
        field = fields_by_gid.get(gid)
        if not field:
            refuse(f"field {gid} is not a custom field on project {project}; nothing written")
        kind = field.get("resource_subtype")
        if kind == "date":
            if not DATE_RE.match(raw) or not _valid_date(raw):
                refuse(f"{field.get('name')}: a date must be YYYY-MM-DD, got {raw!r}")
            wanted[gid] = raw
        elif kind == "enum":
            if raw not in {o.get("gid") for o in field.get("enum_options") or []}:
                refuse(f"{raw} is not an option of {field.get('name')} ({gid}); nothing written")
            wanted[gid] = raw
        elif kind == "number":
            try:
                num = float(raw)
            except ValueError:
                num = None
            if num is None or not math.isfinite(num):
                refuse(f"{field.get('name')}: a number field needs a number, got {raw!r}")
            precision = field.get("precision")
            if isinstance(precision, int) and round(num, precision) != num:
                refuse(f"{field.get('name')}: the field keeps {precision} decimal places; Asana would round {raw!r}")
            wanted[gid] = int(num) if num.is_integer() else num
        elif kind == "text":
            if not raw:
                refuse(f"{field.get('name')}: an empty value would clear the field; use --clear-field {gid}")
            wanted[gid] = raw
        elif kind == "people":
            users = [u.strip() for u in raw.split(",") if u.strip()]
            if not users or not all(u.isascii() and u.isdigit() for u in users):
                refuse(f"{field.get('name')}: a people field needs user gids, comma separated, got {raw!r}")
            wanted[gid] = sorted(set(users))
        else:
            refuse(f"{field.get('name')} is a {kind} field; this script sets date, enum, number, text and people only")
    return wanted


def _payload_value(field, value):
    kind = field.get("resource_subtype")
    if value is None:
        return [] if kind == "people" else None   # Asana clears a people field with []
    if kind == "date":
        return {"date": value}
    return value


def _same(a, b):
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return float(a) == float(b)
    return a == b


def _read_archived(project, token):
    """GET the project's name and archived flag; a reply that is not an object raises."""
    data = _asana.request("GET", f"/projects/{project}", token,
                          params={"opt_fields": "name,archived"}).get("data") or {}
    if not isinstance(data, dict):
        raise ValueError(f"unexpected project data: {type(data).__name__}")
    return data


def _archive(project, token, want, args):
    """Set the project's archived flag to `want`, then read it back."""
    word = "archived" if want else "unarchived"
    try:
        before = _read_archived(project, token)
    except Exception as exc:  # a dry run too: no read, no answer
        print(f"FAILED: could not read project {project} ({type(exc).__name__}: {exc}); nothing written",
              file=sys.stderr)
        sys.exit(1)
    name = before.get("name") or project
    if not isinstance(before.get("archived"), bool):
        print(f"FAILED: project {project} read back with no archived flag; nothing written", file=sys.stderr)
        sys.exit(1)
    if before["archived"] is want:
        print(f"ALREADY {word} {name}")
        return 0
    payload = {"data": {"archived": want}}
    if args.dry_run:
        print(f"DRY_RUN PUT /projects/{project} ({name})")
        print(f"  archived: {before['archived']} -> {want}")
        print(json.dumps(payload, indent=2))
        return 0
    _asana.write_gate(args)
    write_error = None
    try:
        _asana.request("PUT", f"/projects/{project}", token, data=payload)
    except Exception as exc:  # the write may or may not have landed: the read-back decides
        write_error = f"{type(exc).__name__}: {exc}"
    try:
        after = _read_archived(project, token)
    except Exception as exc:
        print(f"UNCERTAIN: PUT /projects/{project} was sent"
              + (f" and failed ({write_error})" if write_error else "")
              + f", but the read-back failed ({type(exc).__name__}); read project {project} before running again")
        sys.exit(4)
    if after.get("archived") is not want:
        reason = f"write failed ({write_error}); " if write_error else ""
        print(f"FAILED: {reason}project {project} reads archived={after.get('archived')}, expected {want}")
        sys.exit(1)
    print(f"{word.upper()} {after.get('name') or name}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("project", help="project gid or URL")
    parser.add_argument("--custom-field", action="append", default=[], metavar="FIELD_GID=VALUE",
                        help="repeatable; date YYYY-MM-DD, enum option gid, number, text, or people user gids (comma separated)")
    parser.add_argument("--clear-field", action="append", default=[], metavar="FIELD_GID",
                        help="repeatable; empty a date, enum, number, text or people field (null; [] for people)")
    state = parser.add_mutually_exclusive_group()
    state.add_argument("--archive", action="store_true", help="archive the project (no field change in the same call)")
    state.add_argument("--unarchive", action="store_true", help="undo an archive (no field change in the same call)")
    parser.add_argument("--dry-run", action="store_true", help="read and check only; write nothing")
    _asana.add_token_args(parser)
    _asana.add_approved_arg(parser)
    args = parser.parse_args(argv)
    if (args.archive or args.unarchive) and (args.custom_field or args.clear_field):
        parser.error("--archive and --unarchive cannot be combined with a field change")
    if not args.custom_field and not args.clear_field and not (args.archive or args.unarchive):
        parser.error("give at least one --custom-field or --clear-field, or --archive or --unarchive")

    project = project_gid(args.project)
    token = _asana.fetch_token(**_asana.token_request(args))
    if args.archive or args.unarchive:
        return _archive(project, token, bool(args.archive), args)
    try:
        before = _read(project, token)
    except Exception as exc:  # a dry run too: no read, no answer
        print(f"FAILED: could not read project {project} ({type(exc).__name__}: {exc}); nothing written",
              file=sys.stderr)
        sys.exit(1)
    fields_by_gid = {f.get("gid"): f for f in before.get("custom_fields") or []}
    wanted = _parse(args.custom_field, fields_by_gid, project, args.clear_field)

    todo = {gid: v for gid, v in wanted.items() if not _same(_current(fields_by_gid[gid]), v)}
    if not todo:
        print("ALREADY " + ", ".join(fields_by_gid[g].get("name") or g for g in wanted))
        return 0

    payload = {"data": {"custom_fields": {g: _payload_value(fields_by_gid[g], v) for g, v in todo.items()}}}
    if args.dry_run:
        print(f"DRY_RUN PUT /projects/{project} ({before.get('name') or project})")
        for g, v in todo.items():
            f = fields_by_gid[g]
            print(f"  {f.get('name')}: {_shown(f, _current(f))} -> {_shown(f, v)}")
        print(json.dumps(payload, indent=2))
        return 0

    _asana.write_gate(args)
    write_error = None
    try:
        _asana.request("PUT", f"/projects/{project}", token, data=payload)
    except Exception as exc:  # the write may or may not have landed: the read-back decides
        write_error = f"{type(exc).__name__}: {exc}"

    try:
        after = _read(project, token)
    except Exception as exc:
        print(f"UNCERTAIN: PUT /projects/{project} was sent"
              + (f" and failed ({write_error})" if write_error else "")
              + f", but the read-back failed ({type(exc).__name__}); read project {project} before running again")
        sys.exit(4)
    after_by_gid = {f.get("gid"): f for f in after.get("custom_fields") or []}
    wrong = [g for g, v in todo.items()
             if g not in after_by_gid or not _same(_current(after_by_gid[g]), v)]
    if wrong:
        reason = f"write failed ({write_error}); " if write_error else ""
        detail = "; ".join(
            (f"{fields_by_gid[g].get('name')} is missing from the read-back" if g not in after_by_gid else
             f"{fields_by_gid[g].get('name')} reads {_shown(fields_by_gid[g], _current(after_by_gid[g]))},"
             f" expected {_shown(fields_by_gid[g], todo[g])}") for g in wrong)
        print(f"FAILED: {reason}project {project}: {detail}")
        sys.exit(1)
    parts = [f"{fields_by_gid[g].get('name')} = {_shown(fields_by_gid[g], v)}" for g, v in todo.items()]
    print(f"UPDATED {after.get('name') or project} | " + "; ".join(parts))
    return 0


if __name__ == "__main__":
    sys.exit(main())
