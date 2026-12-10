#!/usr/bin/env python3
"""Setup check for the asana-update scripts: which commands will work on this machine, and the
exact fix for each one that will not.

  python3 scripts/check_setup.py

It reads ~/.claude/asana-update.config.json (or ASANA_UPDATE_CONFIG) and/or ASANA_TOKEN,
checks the configured Asana tokens (never printing one), asks Asana `GET /users/me`, checks
`workspace_gid` if set, and prints a table. It writes nothing to Asana and changes no file.

Exit codes:
  0  every row is OK
  1  a row is NOT SET UP or FAIL (the table names the fix; NOT SET UP is fine for a command you never use)
  2  the config file is invalid JSON (unreadable or not a JSON object)
"""

from __future__ import annotations

import os
import subprocess
import sys
import urllib.error

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _asana  # noqa: E402

USERS_ME = {"opt_fields": "gid,name,email,workspaces.gid,workspaces.name"}

WRITE_COMMANDS = ("post_comment, edit_comment, update_task, append_description, attach_file, "
                  "find_task, read_task, create_task")


def _read_token(personal: bool = False) -> tuple:
    """(token or None, message). The token is returned to the caller only, never printed."""
    try:
        return _asana.fetch_token(personal=personal), ""
    except SystemExit as exc:
        return None, str(exc)
    except subprocess.CalledProcessError as exc:
        return None, (exc.stderr or "").strip() or str(exc)


def _whoami(token: str) -> tuple:
    """(user dict or None, message)."""
    try:
        return _asana.request("GET", "/users/me", token, params=USERS_ME)["data"], ""
    except urllib.error.HTTPError as exc:
        if exc.code == 401:
            return None, ("Asana refused the token (HTTP 401): it is revoked or not an Asana token. "
                          "Fix: create a fresh personal access token in Asana > My settings > Apps > "
                          "Developer apps")
        return None, f"Asana answered HTTP {exc.code} to GET /users/me"
    except (urllib.error.URLError, RuntimeError, OSError) as exc:
        return None, f"could not reach Asana ({type(exc).__name__}: {str(exc)[:100]}). Check the network and run again"
    except (KeyError, TypeError, ValueError):
        return None, "Asana's answer to GET /users/me was not the expected shape"


def _token_row(label_commands: str, personal: bool, rows: list,
               workspace: str = "", optional: bool = False):
    token, msg = _read_token(personal=personal)
    if token is None:
        status = "NOT SET UP" if optional else "FAIL"
        rows.append((label_commands, status, msg))
        return None
    user, msg = _whoami(token)
    if user is None:
        rows.append((label_commands, "FAIL", msg))
        return None
    who = user.get("name") or user.get("gid") or "?"
    if workspace:
        spaces = {w.get("gid"): w.get("name") for w in (user.get("workspaces") or []) if isinstance(w, dict)}
        if workspace not in spaces:
            seen = ", ".join(sorted(f"{n} ({g})" for g, n in spaces.items())) or "none"
            rows.append((label_commands, "FAIL",
                         f"token works (user {who}) but cannot see workspace {workspace}; it sees: {seen}. "
                         "Fix: check workspace_gid in your config or use a token in that workspace"))
            return user
        rows.append((label_commands, "OK", f"token works; user {who}; workspace {spaces[workspace]} visible"))
        return user
    rows.append((label_commands, "OK", f"token works; user {who}"))
    return user


def main() -> int:
    print(f"Config file: {_asana.CONFIG_PATH} ({_asana.CONFIG_STATUS})")
    if _asana.CONFIG_STATUS == "invalid":
        print(f"FAIL  Config at {_asana.CONFIG_PATH} is not valid JSON. Fix it, or copy {_asana.TEMPLATE} again.")
        print("\nSetup check: config unusable (exit 2).")
        return 2

    rows: list = []
    _token_row(WRITE_COMMANDS, False, rows, workspace=_asana.WORKSPACE)

    if _asana.MY_USER_GID or _asana.MY_EMAIL:
        rows.append(("author line (comments say an agent wrote them)", "OK",
                     "user_gid / user_email is set"))
    else:
        rows.append(("author line (comments say an agent wrote them)", "NOT SET UP",
                     "set user_gid or user_email in the config; writes with a non-agent token still carry the line"))

    if _asana.PERSONAL_TOKEN_SECRET or os.environ.get("ASANA_PERSONAL_TOKEN"):
        _token_row("log_time / edit_time_entry", True, rows)
    else:
        rows.append(("log_time / edit_time_entry", "NOT SET UP",
                     "personal_token_secret / ASANA_PERSONAL_TOKEN not set (falls back to default token)"))

    return _finish(rows)


def _finish(rows: list) -> int:
    width = max(len(r[0]) for r in rows)
    print()
    print(f"{'COMMANDS'.ljust(width)}  {'STATUS'.ljust(10)}  DETAIL / FIX")
    for cmds, status, detail in rows:
        print(f"{cmds.ljust(width)}  {status.ljust(10)}  {detail}")
    bad = [r for r in rows if r[1] != "OK"]
    print()
    if not bad:
        print("Setup check: every row is OK (exit 0).")
        return 0
    print(f"Setup check: {len(rows) - len(bad)} of {len(rows)} rows OK (exit 1). NOT SET UP rows are "
          "fine if you never need those commands; FAIL rows show the fix.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
