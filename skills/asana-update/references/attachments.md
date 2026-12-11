# Attachments: attach, delete and download

Read this before you attach, delete or download a task's files.

### Attach files - `attach_file.py`

Attaches files to a task and posts the comment that goes with them, in one step. Pick the shape with `--comment`:

| `--comment` | files | the comment | use it for |
|---|---|---|---|
| `link` | exactly one | your body, then a link to the file | showing something with what the comment says: a QA or debugging screenshot, a piece of evidence |
| `name` | one or more | your body, the `--mention` tags, then each file's exact name in a list; **nothing linked** | handing documents to whoever is tagged; they find the files by name in the task's attachment list |
| `none` | one or more | no comment | the mention lives elsewhere (for example a description that names the file) |

```bash
# Dry run first: prints the files and the full comment, sends nothing. Show it to the user.
python3 scripts/attach_file.py <task> --file /tmp/handover.md --file /tmp/test-results.txt \
  --comment name --body-file /tmp/body.html --mention <user_gid> --dry-run
# Then the same command without --dry-run, on the user's go.
```

Attaching and tagging are writes like any other: draft first. A file shows its contents to everyone who can open the task, and tags notify people, so both are part of what you show.

- **Another name on the task:** one `--name` per `--file`, in the same order (for example a phone photo `IMG_0001.pdf` as `--name "Receipt_2026-05-01.pdf"`). A name with no extension keeps the file's own. Do not copy a file to a temporary name instead: the resume command would point at a file that is gone.
- **When it stops.** A refusal before anything is sent prints one line saying why. Once sending has started, a failure prints a `STOPPED` block (what landed with gids, what did not, whether the comment posted) and a `Resume with:` command. Tell the user, record the resume command wherever your work is tracked, and run it once Asana works again. `--resume <attachment gid>` checks that file is still on the task with the same name and size, skips re-uploading it, uploads the rest, then posts the comment.
- **A lost response is checked, not assumed.** After a failed upload or comment the script re-reads the task. "Reconciled: ..." means exactly one new matching attachment or comment appeared. Everything else (timeout, cut-off reply, 5xx, an unattributable new comment) is `Uncertain` or `UNKNOWN`: look at the task before running the resume command, and if the comment is already there, do not run it.
- **Never rename a file to get past the duplicate check** (a new `--name` counts as a rename). A file whose name is already on the task stops the run (exit 3) unless covered by `--resume`. To remove a file, use `delete_attachment.py`, only on the user's explicit instruction that names the files.
- Refused before anything is sent: credential-looking names (`.env`, `*.pem`, `*key*.json`, anything with "secret", "token" or "credential"; the file's name and its `--name`), a quote, newline or control character or a slash in a name, a `--name` count that does not match `--file`, files over 100 MB, `link` with more than one file, `none` with a body or mentions, and body tags Asana rejects.

### Delete attachments - `delete_attachment.py`

Deletes named attachments from a task, only on the user's explicit instruction that names the files. Never delete a file on your own initiative, and never to get past `attach_file.py`'s duplicate check.

```bash
python3 scripts/delete_attachment.py <task> --attachment <gid> --expect-name file1.jpg \
  --attachment <gid> --expect-name file2.jpg --backup-dir /tmp/asana-backup --dry-run
# Then the same command without --dry-run.
```

It refuses the whole run (exit 2, nothing deleted) when an attachment is on another task or has another name than `--expect-name`, and when the backup of any file cannot be checked (no size from Asana, a failed download, a wrong size). It downloads every file to `--backup-dir` before the first delete; keep the backup, because Asana has no undo. `FAILED` (still there after 4 reads) or `UNCERTAIN` (read-back failed): read the task's attachments before you run it again. For another workspace, pass `--token-secret` / `--token-project`.

### Download attachments - `download_attachments.py`

Saves the files on a task to a local folder, for content that is only a file on the task (such as a photo of a letter). GET only.

```bash
python3 scripts/download_attachments.py <task_url_or_gid> --out /tmp/asana-files --dry-run   # list only
python3 scripts/download_attachments.py <task> --out /tmp/asana-files                          # download
python3 scripts/download_attachments.py <task> --out /tmp/asana-files --name-filter letter     # name contains "letter", any case
```

- Do not fetch `download_url` with a hand-written call. A task in another workspace needs `--token-secret` / `--token-project`.
- It never overwrites (`SKIP`), prints `LINK-ONLY` for an external link, and `WARN` when a size differs from what Asana gave.
- `--out` outside any git work tree: a folder inside one is refused (exit 2) unless `--allow-git-dir`, because attachments can hold private data. Never put them in a repo.
- Exit 1 = a download failed; the other files still run, so read the `FAILED` lines and run it again (finished files print `SKIP`).
