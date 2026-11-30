# Setup for the public-link audit

The scripts act as Workspace users through a service account with domain-wide delegation (DWD). You need a Google
Workspace super admin to authorize it once.

## Install

- Python 3.10 or later.
- `pip install google-auth requests`

## 1. Create the service account and key

1. In the Google Cloud console, pick or create a project.
2. Enable the **Google Drive API** and the **Admin SDK API** for that project.
3. Create a service account. Open it, then **Keys > Add key > Create new key > JSON**. Save the file somewhere outside any
   git repo, for example `/path/to/key.json`.
   Some organizations block key creation with the organization policy `iam.disableServiceAccountKeyCreation`. An
   organization policy admin must allow key creation for this project first.
4. Note the service account's **client ID** (a long number on its details page).

## 2. Authorize the client for delegation

A super admin does this in the Workspace Admin console: **Security > Access and data control > API controls > Domain-wide
delegation > Add new**. Enter the client ID and these scopes:

| Scope | Needed for |
|---|---|
| `https://www.googleapis.com/auth/drive.metadata.readonly` | audit (reads file metadata, never content) |
| `https://www.googleapis.com/auth/admin.directory.user.readonly` | audit in tenant mode (lists users) |
| `https://www.googleapis.com/auth/drive` | fix and undo only |

For an audit-only setup, leave out the `drive` scope. The audit then cannot change anything, even by mistake. Add `drive`
later, when someone is ready to remove links.

Changes can take a few minutes to apply.

## 3. Key hygiene

- `chmod 600 /path/to/key.json`.
- Never commit the key, paste it into chat or copy it into a shared folder.
- The scripts read the key file, keep tokens in memory only, and never print either.
- Delete the key in the Cloud console when you finish.

## 4. Point the scripts at the key

Pass `--key-file /path/to/key.json`, or set `GOOGLE_APPLICATION_CREDENTIALS` to that path. The flag wins when both are set.

`--admin` is the account the scripts act as when a call names no user. Use a Workspace admin address. A call with no user
and no `--admin` stops with `no user to act as`.

The account named in `--tenant-admin` must be able to list users: a super admin, or an admin role with user read.

## Example commands

Run these from a folder you can write to. `--out` is created if it does not exist. Add `--control <file id>` for a file you
know is shared by link.

One user's My Drive:

```
python3 "${CLAUDE_SKILL_DIR}/scripts/audit.py" --user you@example.com --admin admin@example.com --key-file /path/to/key.json --control <file id> --out audit-you
```

A whole domain (every user, plus the shared drives they can see):

```
python3 "${CLAUDE_SKILL_DIR}/scripts/audit.py" --tenant-admin admin@example.com --admin admin@example.com --key-file /path/to/key.json --control <file id> --out audit-domain
```

`fix.py` and `undo.py` take the same `--key-file` and `--admin`. They act as the user named in the CSV column `acted_as`.

## Troubleshooting

| What you see | Likely cause |
|---|---|
| `no service-account key` (exit 2) | neither `--key-file` nor `GOOGLE_APPLICATION_CREDENTIALS` is set |
| `key file not found` (exit 2) | the `--key-file` path (or `GOOGLE_APPLICATION_CREDENTIALS`) points at a file that does not exist: check the path |
| `key file is not a usable service-account key` (exit 2) | the file is not the JSON key of a service account (wrong file, cut off, or edited): create a new key in step 1 |
| `google-auth is not installed` (exit 2) | run `pip install google-auth requests` |
| `the requests package is missing` (exit 2) | run `pip install requests` |
| `token refused (unauthorized_client)` for every user | the client ID or a scope is missing from the delegation list in step 2 |
| `token refused (invalid_grant)` for one user | that user does not exist, is not in your domain, or the admin address is wrong |
| `HTTP 403` on the user list | the acting admin is not allowed to read the directory |
| `token refresh failed: network error` | no route to Google: check the network, then run again |
