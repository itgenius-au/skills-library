#!/usr/bin/env python3
"""Download the attachments of one Asana task to a local folder. Read-only: GET only.

    download_attachments.py <task_url_or_gid> --out <dir>
    download_attachments.py <task> --out <dir> --dry-run          # list only, download nothing
    download_attachments.py <task> --out <dir> --name-filter ato  # name contains "ato", any case
    download_attachments.py <task> --out <dir> --token-secret other-ws-token   # another workspace

For each attachment it prints: gid | created_at | name | size | host.

  SAVED <path> <n> bytes      the file is in --out as <gid>_<safe name>
  SKIP <path>                 that file already exists; it is never overwritten
  LINK-ONLY <gid> <name> <url>  no download_url (for example an external link): not downloaded
  FAILED <gid> <name> <why>   the download failed; the others still run
  WARN                        the size on disk differs from the size Asana gave (file is kept)
  DRY-RUN <path>              what a real run would save

File names are made safe: a slash, a backslash, a control character or ".." becomes "_".
--out is created with mode 0700. A folder inside a git work tree is refused unless you pass
--allow-git-dir: attachments can hold private data and must not reach a commit.
The Asana token goes only to the Asana API; the signed file link is fetched without it.

Exit 0 = all done (or dry run). Exit 1 = a download or the listing failed (the other files
still run). Exit 2 = usage or token error, or a 401/403/404 on the listing; nothing downloaded.
Another workspace: --token-secret <secret> [--token-project <GCP project>].
"""

import argparse
import os
import re
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request

from _asana import add_token_args, extract_task_gid, fetch_token, request, task_url, token_request

LIST_FIELDS = "name,size,download_url,host,created_at,resource_subtype,view_url,permalink_url"
MAX_NAME_BYTES = 150  # of the file name; with the gid and ".part" it stays under 255
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def safe_name(name):
    """A file name that cannot leave --out: no slash, backslash, control character or '..'."""
    text = _CONTROL_RE.sub("_", str(name or ""))
    text = text.replace("/", "_").replace("\\", "_").replace("..", "_").strip()
    if not text.strip("._ "):
        text = "attachment"
    # Cut on bytes, not characters: a file name limit is in bytes (80 CJK characters are 240).
    return text.encode("utf-8", errors="replace")[:MAX_NAME_BYTES].decode("utf-8", errors="ignore")


def show(text):
    """Text for the terminal: control characters (escape codes) removed."""
    return _CONTROL_RE.sub("?", str(text))


def list_attachments(task_gid, token):
    """Every attachment of the task: follow next_page until Asana returns none."""
    params = {"limit": 100, "opt_fields": LIST_FIELDS}
    rows = []
    while True:
        resp = request("GET", f"/tasks/{task_gid}/attachments", token, params=dict(params))
        rows.extend(resp.get("data") or [])
        next_page = resp.get("next_page")
        if not next_page or not next_page.get("offset"):
            return rows
        params["offset"] = next_page["offset"]


def in_git_work_tree(path):
    """True when path, or a folder above it, is a git work tree.

    A `.git` file (a linked worktree or submodule) counts. A `.git` folder counts only
    when it holds HEAD, so an empty stray `.git` folder (for example /tmp/.git) does not.
    """
    current = os.path.realpath(path)
    while True:
        marker = os.path.join(current, ".git")
        if os.path.isfile(marker) or os.path.isfile(os.path.join(marker, "HEAD")):
            return True
        parent = os.path.dirname(current)
        if parent == current:
            return False
        current = parent


def download(url, path):
    """Fetch a signed file link into a NEW file (never overwrites). No Asana token is sent."""
    written = 0
    with urllib.request.urlopen(url, timeout=60) as response, open(path, "xb") as dest:
        while True:
            chunk = response.read(1024 * 256)
            if not chunk:
                return written
            dest.write(chunk)
            written += len(chunk)


def _remove(path):
    try:
        os.unlink(path)
    except OSError:
        pass


def place(part, dest):
    """Move the finished part file to dest without ever replacing an existing file.

    Returns False when dest appeared meanwhile (the part file is removed)."""
    try:
        os.link(part, dest)
    except FileExistsError:
        _remove(part)
        return False
    except OSError:
        # No hard links here (for example a FAT stick): copy into a NEW file. An exclusive
        # create never replaces a file that appeared meanwhile.
        try:
            out = open(dest, "xb")
        except FileExistsError:
            _remove(part)
            return False
        try:
            with out, open(part, "rb") as src:
                shutil.copyfileobj(src, out)
        except BaseException:
            _remove(dest)  # the file this call created, never one that was there before
            raise
    _remove(part)  # dest is complete; a leftover part file is removed by the next run
    return True


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("task", help="Task GID or any Asana task URL")
    p.add_argument("--out", required=True, help="Folder to save into (created with mode 0700)")
    p.add_argument("--name-filter", metavar="TEXT",
                   help="Only attachments whose name contains TEXT (any case)")
    p.add_argument("--dry-run", action="store_true", help="List only; download nothing")
    p.add_argument("--allow-git-dir", action="store_true",
                   help="Allow --out inside a git work tree (attachments can hold private data)")
    add_token_args(p)
    args = p.parse_args(argv)
    try:
        task_gid = extract_task_gid(args.task)
    except ValueError as exc:
        p.error(str(exc))
    if not args.out.strip():
        p.error("--out is empty")
    if not args.allow_git_dir and in_git_work_tree(args.out):
        p.error(f"refusing: --out {args.out!r} is inside a git work tree and the files may "
                "hold private data. Pick a folder outside it, or pass --allow-git-dir.")
    try:
        token = fetch_token(**token_request(args))
    except SystemExit as exc:  # a bad token option, or fetch_token's SetupError (exit 2, already printed)
        if isinstance(exc.code, str):
            print(exc.code, file=sys.stderr)
        sys.exit(2)

    try:
        rows = list_attachments(task_gid, token)
    except urllib.error.HTTPError as exc:
        hint = ""
        if exc.code in (401, 403, 404):
            hint = (" No task with this gid is visible to this token: check the gid, or for "
                    "another workspace pass --token-secret/--token-project.")
        print(f"listing failed, nothing downloaded: HTTP {exc.code} on "
              f"GET /tasks/{task_gid}/attachments.{hint}", file=sys.stderr)
        sys.exit(2 if exc.code in (401, 403, 404) else 1)
    except RuntimeError as exc:  # retries used up (network or 5xx)
        print(f"listing failed, nothing downloaded (task {task_gid}): {exc}", file=sys.stderr)
        sys.exit(1)

    if args.name_filter:
        needle = args.name_filter.lower()
        rows = [r for r in rows if needle in str(r.get("name") or "").lower()]
    if not rows:
        print("no matching attachments on " + task_url(task_gid))
        return

    out_dir = args.out
    if not args.dry_run:
        try:
            os.makedirs(out_dir, mode=0o700, exist_ok=True)
        except OSError as exc:
            print(f"cannot create --out {out_dir!r}: {exc}", file=sys.stderr)
            sys.exit(2)

    counts = {"saved": 0, "skipped": 0, "link_only": 0, "failed": 0}
    for row in rows:
        gid = re.sub(r"\D", "", str(row.get("gid") or "")) or "unknown"
        name = row.get("name") or ""
        size = row.get("size")
        print(f"{gid} | {row.get('created_at') or '-'} | {show(name)} | "
              f"{size if size is not None else '-'} | {row.get('host') or '-'}")
        url = row.get("download_url")
        if not url:
            view = row.get("view_url") or row.get("permalink_url") or task_url(task_gid)
            print(f"LINK-ONLY {gid} {show(name)} {show(view)}")
            counts["link_only"] += 1
            continue
        dest = os.path.join(out_dir, f"{gid}_{safe_name(name)}")
        if args.dry_run:
            print(f"DRY-RUN {dest}")
            continue
        if os.path.lexists(dest):
            print(f"SKIP {dest}")
            counts["skipped"] += 1
            continue
        if urllib.parse.urlparse(url).scheme != "https":
            print(f"FAILED {gid} {show(name)} download_url is not https; not fetched")
            counts["failed"] += 1
            continue
        part = dest + ".part"
        try:
            try:
                os.unlink(part)  # a leftover of an earlier crashed run
            except FileNotFoundError:
                pass
            written = download(url, part)
            if not place(part, dest):
                print(f"SKIP {dest}")
                counts["skipped"] += 1
                continue
        except Exception as exc:  # one failed download must not stop the others
            try:
                os.unlink(part)
            except OSError:
                pass
            print(f"FAILED {gid} {show(name)} {type(exc).__name__}: {show(exc)[:200]}")
            counts["failed"] += 1
            continue
        print(f"SAVED {dest} {written} bytes")
        counts["saved"] += 1
        if type(size) is int and size != written:
            print(f"WARN {gid} size mismatch: Asana says {size} bytes, saved {written}; "
                  "the file is kept, check it", file=sys.stderr)

    print(f"DONE saved={counts['saved']} skipped={counts['skipped']} "
          f"link-only={counts['link_only']} failed={counts['failed']}"
          + (" (dry run, nothing downloaded)" if args.dry_run else ""))
    if counts["failed"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
