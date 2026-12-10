"""A user's write defaults (optional `write_defaults` block in ~/.claude/asana-update.config.json).

Pure functions, no I/O. `_asana.py` reads the block once at import and keeps the parsed
result in `_asana.WRITE_DEFAULTS`. When the block is empty, missing or all-default, every
check below is a no-op so callers with no setting behave as before.

Keys (all optional):

    post_mode          "draft-first" | "post" | "" (unset)
    max_summary_chars  whole number; 0 = no personal limit (the built-in 400 stays a warning)
    tag_never          emails or Asana user gids never to @mention
    tag_always         emails or gids to warn about when a comment tags none of them
    save_place         {"asana_project_gid": "<gid>"}: default project for a plain create
                       when neither --project nor --parent is passed
"""

POST_MODES = ("draft-first", "post")

EMPTY = {
    "post_mode": "",
    "max_summary_chars": 0,
    "tag_never": [],
    "tag_always": [],
    "save_place_project": "",
}


def _str_list(value, name):
    if value in (None, ""):
        return [], None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        return [], f"write_defaults.{name} must be a list of strings"
    items = [v.strip().lower() for v in value if v.strip()]
    for item in items:
        if "@" not in item and not item.isdigit():
            return [], (f"write_defaults.{name} entry {item!r} is neither an email nor an "
                        "Asana user gid (digits)")
    return items, None


def parse(raw):
    """Return (defaults, problem). `defaults` always has every key of EMPTY. `problem` is
    None or one sentence naming the bad key; on a problem `defaults` is EMPTY, and a
    write that would use the block must stop (see gate_message)."""
    out = {k: (list(v) if isinstance(v, list) else v) for k, v in EMPTY.items()}
    if raw in (None, ""):
        return out, None
    if not isinstance(raw, dict):
        return dict(EMPTY), "write_defaults must be a JSON object"
    mode = raw.get("post_mode", "")
    if mode is None:
        mode = ""
    if not isinstance(mode, str) or mode.strip().lower() not in ("",) + POST_MODES:
        return dict(EMPTY), "write_defaults.post_mode must be \"draft-first\" or \"post\" (or empty)"
    out["post_mode"] = mode.strip().lower()
    limit = raw.get("max_summary_chars", 0)
    if limit in (None, ""):
        limit = 0
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
        return dict(EMPTY), "write_defaults.max_summary_chars must be a whole number, 0 or more"
    out["max_summary_chars"] = limit
    for key in ("tag_never", "tag_always"):
        out[key], problem = _str_list(raw.get(key), key)
        if problem:
            return dict(EMPTY), problem
    place = raw.get("save_place")
    if place not in (None, ""):
        if not isinstance(place, dict) or not isinstance(place.get("asana_project_gid", ""), str):
            return dict(EMPTY), "write_defaults.save_place must be {\"asana_project_gid\": \"<gid>\"}"
        out["save_place_project"] = place.get("asana_project_gid", "").strip()
    return out, None


def is_default(defaults):
    return defaults == EMPTY


def gate_message(defaults, problem, approved, dry_run):
    """The reason a live write must stop, or None. A dry run never stops. A bad block
    stops every live write, so a typo in post_mode cannot turn draft-first into posting."""
    if dry_run:
        return None
    if problem:
        return (f"nothing written: {problem}. Fix the `write_defaults` block in your "
                "asana-update config.")
    if defaults["post_mode"] == "draft-first" and not approved:
        return ("nothing written: your setting write_defaults.post_mode is draft-first. "
                "Show the user this write first (run it with --dry-run and paste the "
                "result), wait for their go, then run it again with --approved.")
    return None


def tag_problems(defaults, emails, gids, aliases=None):
    """(blocking, warnings) for the people a body tags. `emails` and `gids` are what the
    body names (any case). `aliases` maps an email (lower case) to that person's gid, so a
    rule written as an email matches a mention written as a gid, and the other way round.
    A tag_never match blocks; a tag_always entry that is not tagged is a warning."""
    aliases = {k.strip().lower(): str(v).strip().lower() for k, v in (aliases or {}).items()}

    def ids(value):
        return {value} | ({aliases[value]} if value in aliases else set())

    seen = set()
    for value in [e.strip().lower() for e in emails] + [g.strip().lower() for g in gids]:
        seen |= ids(value)
    blocking = [f"{who} is on your tag_never list: remove that mention, or pass "
                "--skip-shape-check if the user asked for it"
                for who in defaults["tag_never"] if ids(who) & seen]
    warnings = [f"you usually tag {who} (tag_always) and this does not"
                for who in defaults["tag_always"] if not ids(who) & seen]
    return blocking, warnings
