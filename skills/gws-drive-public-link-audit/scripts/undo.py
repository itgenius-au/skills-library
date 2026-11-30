#!/usr/bin/env python3
"""Gated write: put back the links that fix.py removed, from its undo log. A dry run unless --apply.

Usage: undo.py --log undo-<time>.jsonl [--file-id <id>] [--apply] [--key-file PATH --admin A]

Reads only the `intent` lines (written before each DELETE). A link that is still there, because its delete failed or
someone re-shared the file, is skipped. Each link is recreated as the user who removed it (`acted_as` in the log).
Exit 0 = every link recreated or skipped, 1 = a link FAILED or is UNCERTAIN, 2 = usage or an unreadable log.
"""
import argparse
import json
import sys

import common


def read_intents(path):
    """The intent lines of the log. Exits 2 on a missing file or a line that is not JSON: a torn log is not a clean undo."""
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError as e:
        common.stop(f"cannot read the log ({type(e).__name__})")
    out = []
    for n, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            common.stop(f"line {n} of the log is not JSON - nothing was done")
        if isinstance(obj, dict) and obj.get("event") == "intent":
            out.append(obj)
    return out


def is_direct(perm):
    """No permissionDetails (My Drive), or at least one entry that is not inherited. fix.py only deletes direct grants,
    so an inherited-only grant of the same type/domain is not the one it removed."""
    details = perm.get("permissionDetails")
    return not details or any(d.get("inherited") is False for d in details)


def matches(perm, intent):
    return (perm.get("type") == intent["type"] and (intent["type"] == "anyone" or perm.get("domain") == intent.get("domain"))
            and is_direct(perm))


def create_body(intent):
    """The permission to recreate. An anyone link sends no domain."""
    body = {"type": intent["type"], "role": intent["role"]}
    if intent["type"] == "domain":
        body["domain"] = intent["domain"]
    if intent.get("allowFileDiscovery") is not None:
        body["allowFileDiscovery"] = intent["allowFileDiscovery"]
    return body


def restore_one(auth, intent):
    """Recreate one link. Returns (status word, detail)."""
    fid = intent["file_id"]
    try:
        token = auth.token([common.SCOPE_DRIVE], subject=intent["acted_as"])
        if any(matches(p, intent) for p in common.list_permissions(auth, token, fid, common.PERM_FIELDS_DETAILS)):
            return "SKIP exists", ""
        status, body = auth.call("POST", common.permission_url(fid), token, create_body(intent))
    except Exception as e:
        return "FAILED", common.safe_error(e)
    if status in (200, 201):
        return "RECREATED", ""
    if status != 0:
        return "FAILED", common.http_text(status, body)
    try:  # a network error: the create may have landed, so read back
        found = any(matches(p, intent) for p in common.list_permissions(auth, token, fid, common.PERM_FIELDS_DETAILS))
    except Exception:
        return "UNCERTAIN", "network error, then the read-back failed: check by hand"
    return ("RECREATED", "confirmed by read-back") if found else ("FAILED", "not there after a network error")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log", required=True, help="the undo JSONL written by fix.py")
    ap.add_argument("--file-id", help="restore only this file")
    ap.add_argument("--apply", action="store_true", help="really recreate (default: dry run)")
    common.add_auth_args(ap)
    args = ap.parse_args()
    intents = [i for i in read_intents(args.log) if not args.file_id or i["file_id"] == args.file_id]
    if not args.apply:
        for i in intents:
            print(f"PLAN recreate {i['file_id']} {i['type']} {i['role']} {i.get('domain') or ''} as {i['acted_as']}".replace("  ", " "))
        print(f"DRY RUN: {len(intents)} to recreate, nothing changed. Re-run with --apply after the owner's go.")
        sys.exit(0)
    auth = common.Auth(args)
    bad = 0
    for i in intents:
        verdict, detail = restore_one(auth, i)
        bad += verdict in ("FAILED", "UNCERTAIN")
        print(verdict, i["file_id"], i["type"], i["role"], detail)
    print(f"{len(intents)} attempted, {bad} FAILED or UNCERTAIN")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
