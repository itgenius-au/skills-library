"""A user's `write_defaults.post_mode` (optional `write_defaults` block in config).

This skill reads only `post_mode`; other keys in `write_defaults` are ignored
here. Pure functions, no I/O.

When the block is missing, empty or all-default, it parses to post_mode "" and
`gate_message` returns None for every call, so callers with no setting behave as before.
"""

POST_MODES = ("draft-first", "post")


def parse(raw):
    """Return (post_mode, problem) for the `write_defaults` value. post_mode is "", "draft-first"
    or "post". problem is None or one sentence; on a problem post_mode is "" and a live write
    must stop (see gate_message), so a typo can never turn draft-first into posting."""
    if raw in (None, ""):
        return "", None
    if not isinstance(raw, dict):
        return "", "write_defaults must be a JSON object"
    mode = raw.get("post_mode", "")
    if mode is None:
        mode = ""
    if not isinstance(mode, str) or mode.strip().lower() not in ("",) + POST_MODES:
        return "", "write_defaults.post_mode must be \"draft-first\" or \"post\" (or empty)"
    return mode.strip().lower(), None


def parse_config(config):
    """parse() of the `write_defaults` key of a whole parsed config; a config that is not an
    object has no block."""
    return parse(config.get("write_defaults") if isinstance(config, dict) else None)


def gate_message(post_mode, problem, approved, live):
    """The reason a live write must stop, or None. A write that is not live (a dry run, a
    preview, a read) never stops."""
    if not live:
        return None
    if problem:
        return (f"nothing written: {problem}. Fix the `write_defaults` block in your "
                "google-chat-update config.")
    if post_mode == "draft-first" and not approved:
        return ("nothing written: your setting write_defaults.post_mode is draft-first. "
                "Show the user this write first (run it as a dry run or preview and paste "
                "the result), wait for their go, then run it again with --approved.")
    return None
