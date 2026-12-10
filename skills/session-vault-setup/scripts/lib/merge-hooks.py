#!/usr/bin/env python3
"""Idempotently add or remove the session-vault-setup hooks in a Claude Code settings.json.

Adds a UserPromptSubmit -> bq-log-prompt.sh and a Stop -> bq-log-response.sh command
hook, preserving any existing hooks (e.g. an auto-commit hook) and never duplicating.
--remove takes exactly our two commands back out again. Backs up settings.json to
settings.json.bak before writing. Stdlib only.

Windows: Claude Code there needs each hook as `"<bash.exe>" "<script>"`. With --bash-exe,
the hooks are written in that form. Either way, a command that runs the same script through
bash (quoted or not, `/c/...`, `C:/...` or backslashes) counts as the same hook, so a re-run
never appends a duplicate and --remove takes the wrapped form out too. With --bash-exe, an
existing bare entry for our script is rewritten to the wrapped form.
"""

import argparse
import json
import os
import re
import shutil
import sys

# `"<...>bash[.exe]" "<script>"`, each part optionally quoted.
_WRAPPED = re.compile(r'^\s*"?(?P<bash>[^"]*?bash(?:\.exe)?)"?\s+"?(?P<script>[^"]+?)"?\s*$',
                      re.IGNORECASE)


def _win_path(p):
    """Forward slashes, and an MSYS drive (/c/...) as C:/... ."""
    p = p.strip().replace("\\", "/")
    m = re.match(r"^/([a-zA-Z])/", p)
    if m:
        p = m.group(1).upper() + ":/" + p[3:]
    return p


def _norm(p):
    p = _win_path(p)
    if re.match(r"^[a-zA-Z]:/", p):
        p = p.lower()  # Windows paths are case-insensitive
    return p


def _script_of(command):
    """The script a hook command runs: itself, or the script a bash wrapper runs."""
    if _is_wrapped(command):
        return _norm(_WRAPPED.match(command).group("script"))
    return _norm((command or "").strip().strip('"'))


def _same(a, b):
    return a == b or _script_of(a) == _script_of(b)


def wrap(command, bash_exe):
    """The Windows form: `"<bash.exe>" "<script>"` with forward slashes."""
    return '"%s" "%s"' % (_win_path(bash_exe), _win_path(command))


def load(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except FileNotFoundError:
        return {}
    except ValueError as e:
        print("settings.json is not valid JSON: %s" % e, file=sys.stderr)
        sys.exit(1)


def _is_wrapped(command):
    m = _WRAPPED.match(command or "")
    return bool(m) and os.path.basename(_win_path(m.group("bash"))).lower() in ("bash", "bash.exe")


def add(settings, event, command):
    """Add our hook unless it is there. A wrapped command (--bash-exe) also rewrites an existing
    bare entry for the same script, since Claude Code on Windows cannot exec a bare .sh."""
    hooks = settings.setdefault("hooks", {})
    groups = hooks.setdefault(event, [])
    found = False
    changed = False
    for g in groups:
        for h in g.get("hooks", []):
            if not _same(h.get("command"), command):
                continue
            found = True
            if _is_wrapped(command) and not _is_wrapped(h.get("command")):
                h["command"] = command
                changed = True
    if found:
        return changed
    groups.append({"hooks": [{"type": "command", "command": command}]})
    return True


def remove(settings, event, command):
    hooks = settings.get("hooks", {})
    groups = hooks.get(event, [])
    new_groups = []
    changed = False
    for g in groups:
        orig = g.get("hooks", [])
        kept = [h for h in orig if not _same(h.get("command"), command)]
        if len(kept) != len(orig):
            changed = True
        if kept:
            ng = dict(g)
            ng["hooks"] = kept
            new_groups.append(ng)
        elif not orig:
            new_groups.append(g)  # unrelated empty group; leave it
    if changed:
        if new_groups:
            hooks[event] = new_groups
        else:
            hooks.pop(event, None)
    return changed


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--settings", required=True)
    ap.add_argument("--prompt-hook", required=True)
    ap.add_argument("--response-hook", required=True)
    ap.add_argument("--remove", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--bash-exe", help="Windows: write each hook as \"<bash.exe>\" \"<script>\"")
    a = ap.parse_args()
    if a.bash_exe and not a.remove:
        a.prompt_hook = wrap(a.prompt_hook, a.bash_exe)
        a.response_hook = wrap(a.response_hook, a.bash_exe)

    settings = load(a.settings)
    op = remove if a.remove else add
    changed = False
    if op(settings, "UserPromptSubmit", a.prompt_hook):
        changed = True
    if op(settings, "Stop", a.response_hook):
        changed = True

    if not changed:
        print("no change")
        return 0
    if a.dry_run:
        print("[dry-run] would update %s" % a.settings)
        print(json.dumps(settings.get("hooks", {}), indent=2))
        return 0

    if os.path.exists(a.settings):
        shutil.copy2(a.settings, a.settings + ".bak")
    parent = os.path.dirname(a.settings)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(a.settings, "w", encoding="utf-8") as f:
        json.dump(settings, f, indent=2)
        f.write("\n")
    print("updated %s" % a.settings)
    return 0


if __name__ == "__main__":
    sys.exit(main())
