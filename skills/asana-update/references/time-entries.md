# Log and edit a time entry

### Log time - `log_time.py`

```bash
python3 scripts/log_time.py <task> --minutes 30
python3 scripts/log_time.py <task> --minutes 45 --date 2026-04-20
```

Uses `personal_token_secret` (config) or `ASANA_PERSONAL_TOKEN` when set, else the default token. Asana locks a time entry to its creator, so personal time entries should use your own token.

### Edit a time entry - `edit_time_entry.py`

```bash
python3 scripts/edit_time_entry.py --task <task url or gid> --list [--date 2026-11-10]   # find the entry gid
python3 scripts/edit_time_entry.py <entry_gid> --date 2026-11-10 --dry-run
python3 scripts/edit_time_entry.py <entry_gid> --minutes 45 [--date 2026-11-10]
```

Asana locks an entry to its creator: the script uses your personal token and exits 2, writing nothing, when the entry's creator is not the token's user (the message names the login that must run it). It changes minutes (1 to 1440) and date only and never deletes. `FAILED` or `UNCERTAIN` (exit 1): read the entry before you run it again.
