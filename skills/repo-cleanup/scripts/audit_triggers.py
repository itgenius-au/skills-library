#!/usr/bin/env python3
"""Flag scheduled tasks that need a look, from saved `list_triggers` pages. Read-only.

Usage:
  audit_triggers.py [--allow-partial] PAGE.json [PAGE.json ...]

Save every page of `list_triggers` (follow next_cursor until has_more is false) and pass all the
files. A leading "HTTP 200" line in a saved page is ignored.

With more than one page, each page after the first must also record the cursor it was fetched with,
as a top-level "cursor" text field (the first page has no "cursor", or null). The script follows
next_cursor from the first page to the page whose "cursor" equals it, and so on to has_more: false.
A missing page, a page off the chain, a second first page, or a repeated cursor is an incomplete
set (exit 2). One page with has_more: false needs no cursor.

Flags (a task can carry several):
  DROPPED               ended_reason is auto_disabled_session_gone, or the last run FAILED:
                        a follow-up that never ran. Offer a read-only rescue.
  DISABLED-RECURRING    a recurring task that is off with no ended_reason: a watch that turned
                        itself off after a failed read, or one the user turned off. Check which.
  SUSPENDED             the service suspended it (suspension_reason is set)
  DUPLICATE             same name as another task once dates, numbers and case are removed
  PINS-SESSION          an enabled task bound to a session (persistent_session_id): archiving
                        that session ends the task, so the session is protected
  NEW-SESSION-EACH-RUN  an enabled recurring task that starts a new session each run: its run
                        sessions pile up on claude.ai
  UNKNOWN               the row could not be judged (no id, a field of the wrong type, a run
                        status or ended_reason this script does not know, no schedule, or
                        two different records with one id). It gets no other flag; the
                        ended_reason column says why. Read it by hand.

Output: a TSV (id, name, enabled, kind, flags, last_status, ended_reason, next_run,
pinned_session, link), then counts per flag and the list of protected sessions.

Exit 0: every row was read and the page set is complete. Exit 1: at least one row is UNKNOWN,
or the table is PARTIAL (the table is still printed). Exit 2: usage or read error, a page with no
true/false has_more, a broken page chain (a gap, an extra page, no recorded cursor), or a set whose
last page says has_more: true without --allow-partial. With --allow-partial a chain that is
unbroken but ends on has_more: true prints a PARTIAL table and exits 1; a broken chain is still 2.
"""
import argparse
import json
import re
import sys
from collections import Counter, defaultdict

COLUMNS = ["id", "name", "enabled", "kind", "flags", "last_status", "ended_reason", "next_run",
           "pinned_session", "link"]
KNOWN_STATUS = {"SUCCEEDED", "FAILED", "PENDING", "RUNNING"}
KNOWN_ENDED = {"", "run_once_fired", "auto_disabled_session_gone"}
STATUS_PREFIX = "ROUTINE_RUN_STATUS_"
STRING_FIELDS = ("name", "ended_reason", "cron_expression", "run_once_at", "persistent_session_id",
                 "suspension_reason", "next_run_at")


def load_page(path):
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    text = re.sub(r"\AHTTP \d{3}[^\n]*\n", "", text.lstrip())
    try:
        page = json.loads(text)
    except ValueError as e:
        raise ValueError("%s is not JSON: %s" % (path, e))
    if not isinstance(page, dict) or not isinstance(page.get("data"), list):
        raise ValueError('%s is not a list_triggers page (no "data" list)' % path)
    if not isinstance(page.get("has_more"), bool):
        raise ValueError('%s has no true/false "has_more": cannot tell if it is the last page' % path)
    return page


def check_chain(pages):
    """(complete, error). Follow next_cursor from the first page through pages whose own request
    cursor matches, to has_more false. Every page must be on the chain. complete is False when
    the chain is unbroken but its last page still says has_more (later pages were never fetched).
    error is text naming the gap, or '' when the chain holds."""
    if len(pages) == 1:
        if pages[0][1].get("cursor") is not None:
            return False, ("%s was fetched with a cursor, so the pages before it are missing"
                           % pages[0][0])
        return pages[0][1]["has_more"] is False, ""
    firsts = [n for n, p in pages if p.get("cursor") is None]
    if len(firsts) != 1:
        return False, ("%d pages have no recorded \"cursor\" (exactly one first page is expected): "
                       "cannot prove the page set is complete" % len(firsts))
    by_cursor = {}
    for n, p in pages:
        c = p.get("cursor")
        if c is None:
            continue
        if not isinstance(c, str) or not c:
            return False, "%s has a \"cursor\" that is not text" % n
        if c in by_cursor:
            return False, "%s and %s were both fetched with cursor %s" % (by_cursor[c][0], n, cell(c, 40))
        by_cursor[c] = (n, p)
    name, page = firsts[0], dict(pages)[firsts[0]]
    seen = [name]
    while page["has_more"] is True:
        nxt = page.get("next_cursor")
        if len(seen) == len(pages) and not (isinstance(nxt, str) and nxt in by_cursor):
            return False, ""                       # chain ends on has_more: true; nothing is missing before it
        if not isinstance(nxt, str) or not nxt:
            return False, "%s has has_more: true but no next_cursor" % name
        if nxt not in by_cursor:
            return False, "gap: no page was fetched with cursor %s (the page after %s)" % (cell(nxt, 40), name)
        name, page = by_cursor[nxt]
        if name in seen:
            return False, "the page chain loops at %s" % name
        seen.append(name)
    extra = [n for n, _ in pages if n not in seen]
    if extra:
        return False, "page(s) not on the chain from the first page: %s" % ", ".join(extra)
    return True, ""


def unreadable(t):
    """Why this record cannot be judged, or '' when every field that drives a flag is well formed."""
    for k in STRING_FIELDS:
        if t.get(k) is not None and not isinstance(t[k], str):
            return k + " is not text"
    if not isinstance(t.get("enabled"), bool):
        return "enabled is not true/false"
    if t.get("persist_session") is not None and not isinstance(t["persist_session"], bool):
        return "persist_session is not true/false"
    last = t.get("last_run")
    if last is not None:
        if not isinstance(last, dict) or not isinstance(last.get("status"), str):
            return "last_run has no status text"
        status = last["status"]
        short = status[len(STATUS_PREFIX):] if status.startswith(STATUS_PREFIX) else status
        if short not in KNOWN_STATUS:
            return "run status %s is not known" % cell(status, 40)
    if (t.get("ended_reason") or "") not in KNOWN_ENDED:
        return "ended_reason %s is not known" % cell(t["ended_reason"], 40)
    if not t.get("cron_expression") and not t.get("run_once_at"):
        return "no schedule (no cron_expression and no run_once_at)"
    return ""


def topic(name):
    """Name with dates, numbers, punctuation and case removed, for the duplicate test."""
    return " ".join(re.sub(r"[^a-z ]+", " ", str(name).lower()).split())


def cell(value, limit=80):
    return re.sub(r"\s+", " ", str(value if value is not None else "")).strip()[:limit]


def audit(triggers, conflicts=frozenset()):
    """Rows (dicts over COLUMNS) for a list of trigger records. Never raises on a bad record.
    conflicts: ids that came with two different records; each is UNKNOWN."""
    rows, by_topic = [], defaultdict(list)
    for n, t in enumerate(triggers):
        if not isinstance(t, dict) or not isinstance(t.get("id"), str) or not t.get("id"):
            name = cell(t.get("name")) if isinstance(t, dict) else ""
            rows.append(dict.fromkeys(COLUMNS, "") | {"id": "(row %d: no id)" % (n + 1), "name": name,
                                                       "flags": "UNKNOWN"})
            continue
        flags = []
        enabled = t.get("enabled")
        why = unreadable(t)
        if why or t["id"] in conflicts:
            # Never judge a record that cannot be read: no other flag, so it cannot look clean.
            rows.append(dict.fromkeys(COLUMNS, "") | {
                "id": cell(t["id"]), "name": cell(t.get("name")), "enabled": cell(enabled),
                "flags": "UNKNOWN", "ended_reason": cell(why or "two different records share this id"),
                "link": "https://claude.ai/code/routines/" + cell(t["id"])})
            continue
        last = t.get("last_run") or {}
        status = last.get("status") or ""
        short = status[len(STATUS_PREFIX):] if status.startswith(STATUS_PREFIX) else status
        ended = str(t.get("ended_reason") or "")
        cron = str(t.get("cron_expression") or "")
        once = str(t.get("run_once_at") or "")
        kind = "run-once" if once else ("recurring" if cron else "other")
        pinned = str(t.get("persistent_session_id") or "")
        if ended == "auto_disabled_session_gone" or short == "FAILED":
            flags.append("DROPPED")
        if str(t.get("suspension_reason") or ""):
            flags.append("SUSPENDED")
        if enabled is False and kind == "recurring" and not ended:
            flags.append("DISABLED-RECURRING")
        if enabled is True and pinned:
            flags.append("PINS-SESSION")
        if enabled is True and kind == "recurring" and not pinned and not t.get("persist_session"):
            flags.append("NEW-SESSION-EACH-RUN")
        row = {"id": cell(t["id"]), "name": cell(t.get("name")), "enabled": cell(enabled), "kind": kind,
               "flags": flags, "last_status": short, "ended_reason": cell(ended),
               "next_run": cell(t.get("next_run_at")), "pinned_session": cell(pinned),
               "link": "https://claude.ai/code/routines/" + cell(t["id"])}
        rows.append(row)
        if topic(t.get("name")):
            by_topic[topic(t.get("name"))].append(row)
    for group in by_topic.values():
        if len(group) > 1 and any(r["enabled"] == "True" for r in group):
            for r in group:
                r["flags"].append("DUPLICATE")
    for r in rows:
        if isinstance(r["flags"], list):
            r["flags"] = ",".join(r["flags"])
    return rows


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("pages", nargs="*")
    ap.add_argument("--allow-partial", action="store_true")
    args = ap.parse_args(argv)
    if not args.pages:
        print("audit_triggers: give the saved list_triggers page files", file=sys.stderr)
        return 2
    triggers, seen, conflicts, loaded = [], {}, set(), []
    try:
        for path in args.pages:
            page = load_page(path)
            loaded.append((path, page))
            for t in page["data"]:
                tid = t.get("id") if isinstance(t, dict) else None
                if isinstance(tid, str) and tid:
                    if tid in seen:
                        if seen[tid] != t:
                            conflicts.add(tid)      # same id, different content: judge neither
                        continue
                    seen[tid] = t
                triggers.append(t)
    except (OSError, ValueError) as e:
        print("audit_triggers: %s" % e, file=sys.stderr)
        return 2
    complete, gap = check_chain(loaded)
    if gap:
        print("audit_triggers: the page set is incomplete: %s. Fetch the missing pages "
              "(next_cursor) and save each with its cursor." % gap, file=sys.stderr)
        return 2
    if not complete and not args.allow_partial:
        print("audit_triggers: the page set is incomplete: the last page has has_more: true. "
              "Fetch the remaining pages (next_cursor), or pass --allow-partial.", file=sys.stderr)
        return 2
    rows = audit(triggers, conflicts)
    print("\t".join(COLUMNS))
    for r in rows:
        print("\t".join(r[c] for c in COLUMNS))
    print()
    print("# tasks: %d%s" % (len(rows), "" if complete else "   PARTIAL: later pages are missing"))
    counts = Counter(f for r in rows for f in r["flags"].split(",") if f)
    print("flag\tcount")
    for flag, n in sorted(counts.items()):
        print("%s\t%d" % (flag, n))
    pinned = sorted({r["pinned_session"] for r in rows if "PINS-SESSION" in r["flags"].split(",")})
    print("# protected sessions (never archive while the task is on): %s" % (", ".join(pinned) or "none"))
    return 1 if counts.get("UNKNOWN") or not complete else 0


if __name__ == "__main__":
    sys.exit(main())
