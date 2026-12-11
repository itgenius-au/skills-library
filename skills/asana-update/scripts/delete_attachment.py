#!/usr/bin/env python3
"""Back up and delete explicitly named attachments from a task.

    delete_attachment.py <task_url_or_gid> --attachment <gid> --expect-name <name> \
        [--attachment <gid> --expect-name <name> ...] --backup-dir <dir> \
        [--dry-run] [token options]

  DELETED <gid> <name>    the attachment reads back as gone (HTTP 404)
  FAILED <gid> <name>     the attachment still exists after every read-back
  UNCERTAIN <gid> <name>  the read-back failed; read the task's attachments
  NOT TRIED <gid> <name>  an earlier delete stopped the run

Exit 0 = all deleted, or dry run; 1 = stopped at FAILED or UNCERTAIN;
2 = refused before any delete. Every file is backed up before the first delete.
--dry-run reads and checks every file, but downloads and deletes nothing.
Another workspace: --token-secret <secret> [--token-project <GCP project>].

Run only on the user's explicit instruction that names the files. Never delete
a file to get past attach_file.py's duplicate check on your own initiative.
"""

import argparse
from pathlib import Path
import shutil
import sys
from time import sleep
import urllib.error
import urllib.request

# Asana can still return a deleted attachment for a few seconds (seen 3 of 3
# on 2026-11-08), so a read-back that finds it waits and reads again.
READ_BACK_WAITS = (1, 2, 3)

import _asana
from _asana import (
    add_token_args, extract_task_gid, fetch_token, request, task_url, token_request,
)


def download(url, path):
    """Download a signed storage URL without sending the Asana token."""
    with urllib.request.urlopen(url, timeout=60) as response, open(path, "wb") as dest:
        shutil.copyfileobj(response, dest)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("task", help="Task GID or URL")
    p.add_argument("--attachment", action="append", required=True, help="Attachment GID")
    p.add_argument("--expect-name", action="append", default=[], help="Exact attachment name")
    p.add_argument("--backup-dir", required=True, type=Path)
    p.add_argument("--dry-run", action="store_true")
    add_token_args(p)
    _asana.add_approved_arg(p)
    args = p.parse_args(argv)
    if len(args.attachment) != len(args.expect_name):
        p.error("refusing to delete: give one --expect-name per --attachment")
    for gid in args.attachment:
        if not gid.isdigit():
            p.error(f"refusing to delete: attachment {gid!r} is not a gid")
    try:
        task_gid = extract_task_gid(args.task)
    except ValueError as exc:
        p.error(f"refusing to delete: {exc}")
    token = fetch_token(**token_request(args))

    attachments = []
    for gid, expected_name in zip(args.attachment, args.expect_name):
        try:
            row = request("GET", f"/attachments/{gid}", token, params={
                "opt_fields": "name,size,parent.gid,download_url"})["data"]
        except Exception as exc:
            p.error(f"refusing to delete: attachment {gid} read failed ({exc})")
        parent = (row.get("parent") or {}).get("gid")
        if parent != task_gid:
            p.error(f"refusing to delete: attachment {gid} parent expected {task_gid!r}, "
                    f"actual {parent!r}")
        if row.get("name") != expected_name:
            p.error(f"refusing to delete: attachment {gid} name expected {expected_name!r}, "
                    f"actual {row.get('name')!r}")
        if type(row.get("size")) is not int:
            p.error(f"refusing to delete: attachment {gid} has no size from Asana, "
                    "so its backup cannot be verified")
        print(f"{gid} {row['name']} {row['size']} bytes on task {task_gid}")
        attachments.append((gid, row))

    if args.dry_run:
        print("DRY RUN - nothing downloaded or deleted")
        print(task_url(task_gid))
        return

    _asana.write_gate(args)
    try:
        args.backup_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        p.error(f"refusing to delete: cannot create backup directory ({exc})")
    for gid, row in attachments:
        url = row.get("download_url")
        if not url:
            p.error(f"refusing to delete: attachment {gid} has no download_url")
        path = args.backup_dir / f"{gid}-{row['name']}"
        try:
            download(url, path)
            saved_size = path.stat().st_size
        except Exception as exc:
            p.error(f"refusing to delete: attachment {gid} backup failed ({exc})")
        size = row.get("size")
        if saved_size != size:
            p.error(f"refusing to delete: attachment {gid} size expected {size}, "
                    f"saved {saved_size}")
        print(f"BACKED UP {gid} {path}")

    stopped = False
    for gid, row in attachments:
        name = row["name"]
        if stopped:
            print(f"NOT TRIED {gid} {name}")
            continue
        delete_error = None
        try:
            request("DELETE", f"/attachments/{gid}", token)
        except Exception as exc:
            delete_error = exc
        # A DELETE that raises may still have landed; the read-back decides.
        result = None
        for wait in (0, *READ_BACK_WAITS):
            if wait:
                sleep(wait)
            try:
                request("GET", f"/attachments/{gid}", token, params={"opt_fields": "name"})
            except Exception as exc:
                if isinstance(exc, urllib.error.HTTPError) and exc.code == 404:
                    result = "DELETED"
                else:
                    result = exc
                break
        if result == "DELETED":
            print(f"DELETED {gid} {name}")
            continue
        if result is not None:
            print(f"UNCERTAIN {gid} {name}")
            print(f"read-back failed ({result}); read the task's attachments before you run this again",
                  file=sys.stderr)
        else:
            print(f"FAILED {gid} {name}")
            print(f"DELETE raised ({delete_error}); the attachment still exists."
                  if delete_error else "DELETE did not raise; the attachment still exists.",
                  file=sys.stderr)
        stopped = True
    print(task_url(task_gid))
    if stopped:
        sys.exit(1)


if __name__ == "__main__":
    main()
