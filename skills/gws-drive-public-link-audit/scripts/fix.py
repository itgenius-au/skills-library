#!/usr/bin/env python3
"""Gated write: remove the direct anyone/domain link on the file ids the owner approved. A dry run unless --apply.

Usage: fix.py --csv audit.csv --ids-file approved-ids.txt [--apply] [--undo-log undo.jsonl] [--key-file PATH --admin A]

The ids file holds one file id per line (blank lines are ignored): the batch the owner said "go" to after seeing the dry run.
Only rows with inherited = no are removed. Inherited and unknown rows are listed and left alone; so are rows with no user
who can share. Before each DELETE the undo line is written and fsynced to the undo log, so undo.py can restore it.
Exit 0 = every row deleted or skipped, 1 = a row FAILED or is UNCERTAIN, 2 = usage or setup (nothing was done).
"""
import argparse
import csv
import datetime
import os
import sys

import common


def read_ids(path):
    with open(path, encoding="utf-8") as fh:
        ids = [line.strip() for line in fh if line.strip()]
    return list(dict.fromkeys(ids))


def read_rows(path):
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        missing = [c for c in common.COLUMNS if c not in (reader.fieldnames or [])]
        if missing:
            common.stop(f"{path} is not an audit.csv (missing columns: {', '.join(missing)})")
        return list(reader)


def plan(rows):
    """Split rows into (to delete, skip lines). Only a direct link with a sharer is deleted."""
    todo, skips = [], []
    for r in rows:
        tag = f"{r['file_id']} {r['permission_id']} {r['name']}"
        if r["link_type"] not in common.LINK_TYPES:
            skips.append(f"SKIP not an anyone or domain link  {tag}")
        elif r["inherited"] == "yes":
            skips.append(f"SKIP inherited from {r['inherited_from']}  {tag}")
        elif r["inherited"] != "no":
            skips.append(f"SKIP inherited unknown  {tag}")
        elif not r["acted_as"]:
            skips.append(f"SKIP no sharer  {tag}")
        else:
            todo.append(r)
    return todo, skips


def delete_one(auth, r, log):
    """Delete one permission. Returns (status word, detail). The undo line is on disk before the DELETE runs."""
    fid, pid, acted = r["file_id"], r["permission_id"], r["acted_as"]
    try:
        token = auth.token([common.SCOPE_DRIVE], subject=acted)
        status, body = auth.call("GET", common.permission_url(fid, pid, common.PERM_FIELDS_DETAILS), token)
    except Exception as e:
        return "FAILED", common.safe_error(e)
    if status == 404:
        return "SKIP gone", ""
    if status != 200:
        return "FAILED", common.http_text(status, body)
    same = body.get("type") == r["link_type"] and (r["link_type"] == "anyone" or body.get("domain") == r["domain"])
    if not same:
        return "SKIP changed", f"now {body.get('type')}"
    details = [d for d in body.get("permissionDetails") or [] if isinstance(d, dict)]
    if details and all(d.get("inherited") is True for d in details):  # it came back as inherited since the audit
        return "SKIP inherited now", ""
    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    common.append_jsonl(log, dict(
        event="intent", ts=now, file_id=fid, permission_id=pid, type=body["type"], role=body.get("role") or r["role"],
        domain=body.get("domain", ""), allowFileDiscovery=body.get("allowFileDiscovery", r["discoverable"] == "true"),
        acted_as=acted))
    status, body = auth.call("DELETE", common.permission_url(fid, pid), token)
    if status == 204:
        verdict, detail = "DELETED", ""
    elif status == 0:  # a network error: the delete may have landed, so read back
        status, body = auth.call("GET", common.permission_url(fid, pid, common.PERM_FIELDS), token)
        verdict, detail = {404: ("DELETED", "confirmed by read-back"), 200: ("FAILED", "still present after a network error")}.get(
            status, ("UNCERTAIN", "network error, then the read-back failed: check by hand"))
    else:
        verdict, detail = "FAILED", common.http_text(status, body)
    common.append_jsonl(log, dict(event="result", file_id=fid, permission_id=pid, status=verdict))
    return verdict, detail


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--csv", required=True, help="audit.csv from audit.py")
    ap.add_argument("--ids-file", required=True, help="the approved file ids, one per line")
    ap.add_argument("--apply", action="store_true", help="really delete (default: dry run)")
    ap.add_argument("--undo-log", help="JSONL undo log (default: undo-<UTC time>.jsonl beside the CSV)")
    common.add_auth_args(ap)
    args = ap.parse_args()
    ids, rows = read_ids(args.ids_file), read_rows(args.csv)
    by_id = {}
    for r in rows:
        by_id.setdefault(r["file_id"], []).append(r)
    unknown = [i for i in ids if i not in by_id]
    if unknown:
        print("STOP: not in the CSV:", ", ".join(unknown), "- nothing was done", file=sys.stderr)
        sys.exit(2)
    if not ids:
        print("STOP: the ids file has no ids - nothing was done", file=sys.stderr)
        sys.exit(2)
    todo, skips = plan([r for i in ids for r in by_id[i]])
    for line in skips:
        print(line)
    if not args.apply:
        for r in todo:
            print(f"PLAN delete {r['file_id']} {r['permission_id']} {r['link_type']} {r['role']} as {r['acted_as']}  {r['name']}")
        print(f"DRY RUN: {len(todo)} to delete, {len(skips)} skipped, nothing changed. Re-run with --apply after the owner's go.")
        sys.exit(0)
    stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    log = args.undo_log or os.path.join(os.path.dirname(os.path.abspath(args.csv)), f"undo-{stamp}.jsonl")
    auth = common.Auth(args)
    print("undo log:", log)
    bad = 0
    for r in todo:
        verdict, detail = delete_one(auth, r, log)
        bad += verdict in ("FAILED", "UNCERTAIN")
        print(verdict, r["file_id"], r["permission_id"], r["name"], detail)
    print(f"{len(todo)} attempted, {bad} FAILED or UNCERTAIN")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
