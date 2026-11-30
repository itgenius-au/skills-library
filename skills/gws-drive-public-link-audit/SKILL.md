---
name: gws-drive-public-link-audit
description: "Find Google Drive files shared with anyone who has the link or with a whole domain, flag names that look sensitive (passport, licence, ID, tax, payroll, bank, contract, customer export), then remove the direct links on the owner's go with an undo log. Find mode is read-only and metadata-only: it never opens file content. Covers one user's Drive or every user and shared drive in a Workspace domain. Use it for a public-sharing review, a leaked-link check or a Drive clean-up. Triggers on: drive public link audit, anyone with the link audit, find publicly shared files, public drive links, drive sharing audit, remove public links, passport shared publicly, who has a public link, files shared with the whole company."
argument-hint: "--user EMAIL | --tenant-admin ADMIN --out DIR [--control FILE_ID] [--key-file PATH] [--admin ADMIN]"
---

# GWS Drive public-link audit

Find every Drive file that anyone with the link, or a whole domain, can open. Show the person who approves what you found.
Remove a link only after they say "go" on the list shown. Every removal can be undone.

The person who approves is the file's Drive owner or a Workspace admin.

## Prerequisites

- Python 3.10 or later, and `pip install google-auth requests`.
- A service account with domain-wide delegation, and its JSON key. Setup steps, the scopes to authorize and example
  commands are in `references/setup.md`. Read it before the first run.

All scripts are in `scripts/`. Run them with `python3 "${CLAUDE_SKILL_DIR}/scripts/<name>.py"` (or the path to this folder). Pass the key with
`--key-file PATH`, or set `GOOGLE_APPLICATION_CREDENTIALS`. `--admin ADMIN` is the account the scripts act as when a call
names no user. The key stays in memory: nothing prints or copies it.
Tests: `python3 -m pytest "${CLAUDE_SKILL_DIR}"` (they need only `pytest`).

## Rules

- **Find is read-only and metadata-only.** `audit.py` uses the `drive.metadata.readonly` scope. The API itself refuses to
  hand over file content. Never open, download or export a file to judge it.
- **Removing a link needs the approver's plain "go" for each batch.** Show the dry-run list first. The batch is the list you
  showed, nothing more.
- **Inherited and unknown rows are not removed.** A file can get its link from a parent folder or shared drive. Removing it
  there is a wider change and needs its own decision.
- **Keep the undo log.** `fix.py --apply` writes it before each delete. Do not move or edit it until the approver confirms
  the result.
- **Never delete files.** The only write here removes one permission, or puts one back.
- **A zero result needs a positive control.** Pass `--control <a file id you know is shared by link>`. A missing control
  makes the run exit 1.
- **A failed read is not an empty one.** Failed users, legs and domains are printed and give exit 1.

## 1. Audit

```
python3 "${CLAUDE_SKILL_DIR}/scripts/audit.py" --user <email> --control <known public file id> --out <out dir>
python3 "${CLAUDE_SKILL_DIR}/scripts/audit.py" --tenant-admin ADMIN [--tenant-admin ...] --control <id> --out <out dir>
```

- `--user` scans one person's My Drive.
- `--tenant-admin` lists every user of the domain (suspended users too), scans each My Drive, then scans the shared drives
  each user can see.
- The query is `visibility != 'limited'`: anyone with the link, anyone can find, domain with link, domain can find.
- `--out` gets `audit.csv` and `summary.md`. Both are written even when a user failed.

Each row holds: tenant (the domain), owner, drive id, `acted_as`, file id, name, MIME type, modified, link type,
discoverable, role, domain, `inherited`, `inherited_from`, permission id, folder path, `sensitive`, URL.

`inherited` is `yes`, `no` or `unknown`:

- `no` = the link sits on the file itself. This is the only value `fix.py` removes.
- `yes` = a parent folder or shared drive grants it. `inherited_from` names that parent.
- `unknown` = a parent could not be read (for example a folder owned by someone else). Treat it as not removable.

## 2. Review with the approver

1. Read `summary.md`. Show the **sensitive rows first**, then the counts by link type and by inherited.
2. Check the status line. `INCOMPLETE` means a user, leg, domain or control failed. Say so. Do not call it a full result.
3. Ask which files to unshare. Write their file ids, one per line, in an ids file. Blank lines are ignored.

## 3. Fix (on go)

Dry run first. It makes no call and changes nothing:

```
python3 "${CLAUDE_SKILL_DIR}/scripts/fix.py" --csv <out dir>/audit.csv --ids-file <ids file>
```

It prints `PLAN delete` for each direct link and `SKIP` for the rest: `SKIP inherited from <id>`, `SKIP inherited unknown`,
`SKIP no sharer`. An id that is not in the CSV stops the run with exit 2.

Show that list to the approver. On a plain "go", run the same command with `--apply`:

```
python3 "${CLAUDE_SKILL_DIR}/scripts/fix.py" --csv <out dir>/audit.csv --ids-file <ids file> --apply
```

For each row, `fix.py` reads the permission again (`SKIP gone` or `SKIP changed` if it moved), writes the undo line and
syncs it to disk, then deletes. A 204 reply is `DELETED`. If the network fails mid-call, it reads the permission back:
`DELETED`, `FAILED` or `UNCERTAIN`. The undo log is `undo-<UTC time>.jsonl` beside the CSV, or the `--undo-log` path.
Fix needs the `drive` scope in the delegation grant (see `references/setup.md`).

## 4. Undo

Dry run, then apply, with the approver's go:

```
python3 "${CLAUDE_SKILL_DIR}/scripts/undo.py" --log <undo log> [--file-id <id>]
python3 "${CLAUDE_SKILL_DIR}/scripts/undo.py" --log <undo log> [--file-id <id>] --apply
```

`undo.py` reads only the intent lines. It recreates each link with its logged role and discoverability, as the user who
removed it. A link that already exists is skipped. This re-publishes the file, so it is a write that needs a go.

## Failure paths

| Script and exit | What it leaves | What you do |
|---|---|---|
| `audit.py` exit 1 | `audit.csv` and `summary.md` are written but incomplete (a user, leg or domain failed, Drive said `incompleteSearch`, a control is missing, or the token expired in a long run: HTTP 401) | read the FAIL lines, fix the cause, run again; report what was not covered |
| `audit.py` exit 2 | nothing written | usage or setup error (no `--user` or `--tenant-admin`, no key file, an unusable key, or `google-auth` or `requests` not installed): read the message and `references/setup.md` |
| `fix.py` exit 1 | rows marked `FAILED` or `UNCERTAIN`; the undo log holds an intent line for each delete tried | check `UNCERTAIN` rows by hand in Drive; run again for a `FAILED` row only after you know why |
| `fix.py` exit 2 | nothing deleted, no undo log | an id is not in the CSV, the CSV or ids file is wrong, no key file, an unusable key, or a missing package (not for a dry run): fix the input |
| `undo.py` exit 1 | rows marked `FAILED` or `UNCERTAIN` | check the file's sharing in Drive; run again (it skips links that exist) |
| `undo.py` exit 2 | nothing recreated | the log is missing or has a line that is not JSON (do not edit it by guess; ask the approver), or with `--apply` no key, an unusable key or a missing package |
| every user shows `token refused` | no file or link changed | the delegation grant lacks a scope or the client ID: see `references/setup.md` |

## Limits

- A shared drive with no member in the domain is not seen. Drive lists shared drives only through a member. `summary.md`
  states this for domain runs.
- User mode scans My Drive only. Use tenant mode for shared drives.
- A shared-drive item with no user who can share gets `acted_as` empty and `fix.py` skips it (`SKIP no sharer`).
- Tenant mode is mock-tested until its first live run. On that run, check suspended users and shared drives with no
  member who can share.
- A run longer than about an hour can hit an expired token (HTTP 401) and exits 1. Run it again, or split a large domain
  into several runs.
- Names are matched, not content. A file with a plain name can still be sensitive.
