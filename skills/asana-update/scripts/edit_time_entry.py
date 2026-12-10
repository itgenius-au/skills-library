#!/usr/bin/env python3
"""Edit the minutes and/or the date of an EXISTING Asana time entry.

    edit_time_entry.py <entry_gid> --date 2026-11-10 --dry-run
    edit_time_entry.py <entry_gid> --minutes 45
    edit_time_entry.py <entry_gid> --minutes 45 --date 2026-11-10
    edit_time_entry.py --task <task url or gid> --list [--date 2026-11-10]

Use it to fix a wrong entry in place: a day that is wrong (re-date) or minutes
that are wrong. Do not add a second entry to cancel the first one.

Asana locks a time entry to its creator. Only the creator's token can edit it,
so this script uses the personal PAT (asana.personal_pat_secret), as log_time.py
does, and never the service token. It reads the entry first and refuses, with
nothing written (exit 2), unless the entry's creator is the token's own user.

It always prints the task, the creator, the old values and the new values. A
dry run stops there and prints the planned PUT body. When the new values equal
the old ones it prints UNCHANGED and writes nothing. After the PUT it reads the
entry again: every requested field must hold the new value, else it prints
FAILED (exit 1). When the read-back request fails it prints UNCERTAIN (exit 1):
read the entry before you run it again. This script never deletes an entry.

--list finds the entry gid: it prints every entry of --task (gid, date, minutes,
creator), and only reads. --date narrows the list to one day.

Another workspace: --token-secret <secret> [--token-project <GCP project>].
Use the PAT of YOUR login in that workspace.
"""

import argparse
import json
import subprocess
import sys
from datetime import date as date_cls

import _asana
from _asana import add_token_args, extract_task_gid, fetch_token, request, task_url, token_request

ENTRY_FIELDS = "duration_minutes,entered_on,created_by.gid,created_by.name,task.gid,task.name"
MAX_MINUTES = 1440


def parse_date(value):
    try:
        if len(value) != 10:
            raise ValueError(value)
        return date_cls.fromisoformat(value).isoformat()
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not a valid date (use YYYY-MM-DD)")


def parse_minutes(value):
    try:
        minutes = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{value!r} is not a whole number of minutes")
    if not 1 <= minutes <= MAX_MINUTES:
        raise argparse.ArgumentTypeError(f"minutes must be 1 to {MAX_MINUTES}, not {minutes}")
    return minutes


def refuse(message, code=2):
    print(f"refusing: {message}", file=sys.stderr)
    sys.exit(code)


def who(person):
    person = person or {}
    return person.get("name") or person.get("gid") or "unknown"


def list_entries(task_gid, token, only_date=None):
    rows, params = [], {"opt_fields": ENTRY_FIELDS, "limit": 100}
    while True:
        resp = request("GET", f"/tasks/{task_gid}/time_tracking_entries", token,
                       params=dict(params))
        rows.extend(resp.get("data") or [])
        nxt = resp.get("next_page")
        if not nxt:
            break
        params["offset"] = nxt["offset"]
    if only_date:
        rows = [r for r in rows if r.get("entered_on") == only_date]
    return rows


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("entry", nargs="?", help="Time entry GID")
    p.add_argument("--minutes", type=parse_minutes, help=f"New minutes, 1 to {MAX_MINUTES}")
    p.add_argument("--date", type=parse_date, help="New date YYYY-MM-DD (with --list: the day to show)")
    p.add_argument("--task", help="Task URL or GID (with --list)")
    p.add_argument("--list", action="store_true", help="List the entries of --task. Read only.")
    p.add_argument("--dry-run", action="store_true", help="Print the plan; write nothing")
    add_token_args(p)
    _asana.add_approved_arg(p)
    args = p.parse_args(argv)
    token_kwargs = token_request(args)

    if args.list:
        if not args.task:
            refuse("--list needs --task")
        if args.entry or args.minutes is not None:
            refuse("--list only reads: do not pass an entry gid or --minutes")
        try:
            task_gid = extract_task_gid(args.task)
        except ValueError as exc:
            refuse(str(exc))
    else:
        if args.task:
            refuse("--task is only for --list")
        if not args.entry or not args.entry.strip().isdigit():
            refuse(f"{args.entry!r} is not a time entry gid (find it with --task <task> --list)")
        if args.minutes is None and args.date is None:
            refuse("pass --minutes and/or --date")

    try:
        token = fetch_token(personal=True, **token_kwargs)  # NOT the service token
    except subprocess.CalledProcessError as exc:
        refuse(f"nothing changed: could not read secret "
               f"{token_kwargs.get('secret_name', 'default')!r}: "
               f"{(exc.stderr or '').strip() or exc}")

    if args.list:
        rows = list_entries(task_gid, token, args.date)
        print(f"Task: {task_url(task_gid)}")
        for r in rows:
            print(f"{r.get('gid')}  {r.get('entered_on')}  {r.get('duration_minutes')}m  "
                  f"{who(r.get('created_by'))}")
        print(f"{len(rows)} entr{'y' if len(rows) == 1 else 'ies'}")
        return

    entry_gid = args.entry.strip()
    entry = request("GET", f"/time_tracking_entries/{entry_gid}", token,
                    params={"opt_fields": ENTRY_FIELDS})["data"]
    me = request("GET", "/users/me", token, params={"opt_fields": "gid,name"})["data"]
    task = entry.get("task") or {}
    creator = entry.get("created_by") or {}
    old_minutes, old_date = entry.get("duration_minutes"), entry.get("entered_on")
    new_minutes = args.minutes if args.minutes is not None else old_minutes
    new_date = args.date if args.date is not None else old_date

    print(f"Entry {entry_gid} on [{task.get('name') or task.get('gid')}]({task_url(task.get('gid', ''))})")
    print(f"Creator: {who(creator)}")
    print(f"Date:    {old_date} -> {new_date}")
    print(f"Minutes: {old_minutes} -> {new_minutes}")

    if creator.get("gid") != me.get("gid"):
        refuse(f"entry {entry_gid} was logged by {who(creator)}, and this token is "
               f"{who(me)}. Asana lets only the creator edit a time entry: "
               f"{who(creator)} must run this with their own PAT "
               "(--token-secret). Nothing written.")

    body = {}
    if args.minutes is not None and args.minutes != old_minutes:
        body["duration_minutes"] = args.minutes
    if args.date is not None and args.date != old_date:
        body["entered_on"] = args.date
    if not body:
        print("UNCHANGED")
        return

    payload = {"data": body}
    if args.dry_run:
        print("--- planned PUT body ---")
        print(json.dumps(payload, indent=2))
        print("DRY RUN - nothing written")
        return

    _asana.write_gate(args)
    try:
        request("PUT", f"/time_tracking_entries/{entry_gid}", token, data=payload)
    except Exception as exc:
        print(f"FAILED: the write failed ({exc}). Read entry {entry_gid} before you run "
              "this again.", file=sys.stderr)
        print("FAILED")
        sys.exit(1)
    try:
        after = request("GET", f"/time_tracking_entries/{entry_gid}", token,
                        params={"opt_fields": ENTRY_FIELDS})["data"]
    except Exception as exc:
        print(f"UNCERTAIN: the write was sent, but the read-back failed ({exc}). Read "
              f"entry {entry_gid} before you run this again.", file=sys.stderr)
        print("UNCERTAIN")
        sys.exit(1)
    bad = [f"{key} is {after.get(key)!r}, wanted {want!r}"
           for key, want in body.items() if after.get(key) != want]
    if bad:
        print("FAILED: " + "; ".join(bad) + f". Read entry {entry_gid} before you run "
              "this again.", file=sys.stderr)
        print("FAILED")
        sys.exit(1)
    print("OK")
    print(f"Task: {task_url(task.get('gid', ''))}")


if __name__ == "__main__":
    main()
