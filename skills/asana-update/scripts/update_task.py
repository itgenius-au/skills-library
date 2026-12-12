#!/usr/bin/env python3
"""Update fields on an existing Asana task. Refuses to rename by default.

Why: task titles belong to the people who manage the board, and an agent that
rewrites them breaks their search and trust. This script blocks `name` updates
unless --allow-rename is passed. Even then, ask before using it in an agent flow.

    update_task.py <task> --assignee <user_gid_or_email>
    update_task.py <task> --unassign                 # clears the assignee
    update_task.py <task> --due 2026-05-01
    update_task.py <task> --clear-due                # remove the due date (due_on and due_at)
    update_task.py <task> --complete
    update_task.py <task> --custom-field <field_gid>=<value_or_option_gid>
    update_task.py <task> --custom-field <field_gid>=2026-05-01    # date fields
    update_task.py <task> --multi-field <field_gid>=<option_gid>,<option_gid>
    update_task.py <task> --clear-field <field_gid>    # set an enum / text / number / date field to empty (repeatable)
    update_task.py <task> --status-option <option_gid>   # custom-type status (a custom task type)
    update_task.py <task> --add-project <project_gid>=<section_gid>   # cross-post (repeatable)
    update_task.py <task> --move-section <project_gid>=<section_gid>   # move within a project it is already in
    update_task.py <task> --parent <parent_gid_or_url>   # make it a subtask (setParent)
    update_task.py <task> --remove-project <project_gid>   # take it out of a project (repeatable)
    update_task.py <task> --add-follower <email or user_gid>   # add a follower (repeatable), then read back
    update_task.py <task> --remove-follower <user_gid>   # remove a follower, then read back
    update_task.py <task> --add-tag <tag_gid>   # add a tag (repeatable), then read back

Enum fields take the option GID as value. Date fields take YYYY-MM-DD (the
script wraps them in {"date": "..."} as Asana requires). Multi-enum fields
need --multi-field: Asana only accepts a LIST of option GIDs there, and the list
REPLACES every value the field held before.

A custom-type task (resource_subtype custom, a task type your workspace
defines) keeps its status in `custom_type_status_option`, not in a custom
field. --status-option sets it; take the option GID from the task's own
`custom_type.status_options.gid` (never hardcode it: an Asana rule can change
the type after a task is created).

--clear-field sends `custom_fields: {<gid>: null}`, which is how Asana empties an
enum, text, number or date field (`--custom-field <gid>=` is not the same thing).
It fails closed. It reads the task first and refuses, with nothing written, when
the gid is not a custom field on that task. It prints the field name and its old
value, writes, then reads the task again: a field that is still set prints
FAILED and exits 1. A dry run does no reads, so it cannot check the gid.

--clear-due removes the due date: it sends due_on and due_at as null (Asana keeps
a time in due_at). It cannot be combined with --due. It reads the task first and
prints the old date; a task with no due date prints "No due date; nothing to do"
and no write is sent. It reads the task again afterwards: a due date that is
still set prints FAILED (or UNCERTAIN when the read-back fails) and exits 1.
Asana also removes a start date (start_on, start_at) with the due date; the
script prints the old start date when there is one. A dry run prints the
payload and reads nothing.

--add-project adds the task to another project and keeps it in its current
ones. It reads the task first and leaves a project the task is already in
alone, whatever its section, because addProject on a project that holds the
task moves it. It reads the task again afterwards: a lost response can still
have landed, so the read-back decides, and a miss prints PARTIAL and exits 1.
Running the line again is safe.

--move-section moves the task to another section of a project it is already in
(once per call; it cannot be combined with --add-project for the same project).
It reads the task and the section first and refuses, exit 2 with no move,
when the task is not in that project or the section belongs to another project
(it says "nothing written", or "section not moved" when an earlier write in the
same call landed).
A task already in that section prints ALREADY and writes nothing. The write is
the same addProject call --add-project uses. It reads the task again afterwards:
the read-back decides, and a miss prints FAILED (or UNCERTAIN when the read-back
fails) and exits 1. It sends no completion change (a board rule still can: read
the task back). Running the line again is safe.

--parent makes the task a subtask of another task (setParent). It reads both
tasks first and refuses a parent in another workspace: the parent is not set,
but a field change earlier in the same call still stands. It does nothing when
the task already has that parent. A task that has another parent is moved off
it, and the old parent is printed, so read the task first. It reads the task again
afterwards: a lost response can still have landed, so the read-back decides, and
a miss prints FAILED (or UNCERTAIN when the read-back fails) and exits 1. If an
earlier step of the same call already wrote, a failure says "parent not set".
Running the line again is safe.

--remove-project takes the task out of a project (removeProject; repeatable). It
reads the task first. A project the task is not in prints "Not in project" and
does nothing. It refuses, nothing removed, exit 2, when the removal would leave
the task in no project and with no parent (a private orphan task; a field change earlier in the same call still stands), and when the
same gid is also given to --add-project. It reads the task again afterwards:
the read-back decides, and a project the task is still in prints FAILED (or
UNCERTAIN when the read-back fails) and exits 1. A removal is a write: draft it
first. Running the line again is safe, it does nothing for a project already left.

--add-tag adds an existing tag to the task (addTag; repeatable). The value must be
a numeric tag gid, else exit 2 with nothing written. It reads the task first: a tag
already on it prints "Already tagged: <name>" and is not written again. It reads the
task again afterwards: the read-back decides, and a tag still missing prints FAILED
(or UNCERTAIN when the read-back fails) and exits 1. Running the line again is safe.
A dry run prints the payload and reads nothing.

--add-follower adds a person to the task's followers with no comment (addFollowers;
repeatable). Each value is a numeric user gid or an email, resolved to a gid the way
create_task.py --follower does it, BEFORE any write: a bad email exits with nothing
written. It adds only who you name: never add someone by default, and never the subject
of a private or sensitive task. It reads the followers back afterwards and prints
"Following: <names>": the read-back decides, and a person still missing prints
FAILED (or UNCERTAIN when the read-back fails) and exits 1. Adding a person who
already follows is harmless, so running the line again is safe. A dry run prints
the planned followers and writes nothing. With alternate credentials and no profile
workspace, an email is looked up in the task's own workspace (one read). It can be combined with --remove-follower
(a gid in both is refused, exit 2); the add runs first, and a FAILED or UNCERTAIN add
stops the line before the removal, so run the same line again. Use a comment that @mentions the person when
they also need telling what the task is.
"""

import argparse
import subprocess
import json
import sys

import _asana
from _asana import add_token_args, fetch_token, request, task_url, extract_task_gid, token_request, resolve_user_gid, profile_workspace


def parse_custom_field(pair: str):
    if "=" not in pair:
        raise ValueError(f"bad --custom-field: {pair!r} (want gid=value)")
    gid, value = pair.split("=", 1)
    # YYYY-MM-DD -> date object form
    if len(value) == 10 and value[4] == "-" and value[7] == "-":
        return gid, {"date": value}
    return gid, value


def parse_multi_field(pair: str):
    if "=" not in pair:
        raise ValueError(f"bad --multi-field: {pair!r} (want gid=option_gid,option_gid)")
    gid, value = pair.split("=", 1)
    options = [o.strip() for o in value.split(",") if o.strip()]
    if not options:
        raise ValueError(f"bad --multi-field: {pair!r} (no option gids)")
    return gid, options


def parse_add_project(value: str):
    project, has_section, section = value.partition("=")
    gids = [project, section] if has_section else [project]
    if not all(gid.isascii() and gid.isdigit() for gid in gids):
        raise ValueError(f"bad --add-project: {value!r} (want project_gid or project_gid=section_gid)")
    return {"project": project, "section": section} if has_section else {"project": project}


CLEAR_READ_FIELDS = ("custom_fields.gid,custom_fields.name,custom_fields.display_value,"
                     "custom_fields.enum_value.gid,custom_fields.multi_enum_values.gid,"
                     "custom_fields.text_value,custom_fields.number_value,custom_fields.date_value")


def parse_clear_field(value: str):
    if not (value.isascii() and value.isdigit()):
        raise ValueError(f"bad --clear-field: {value!r} (want a numeric field gid)")
    return value


def read_custom_fields(task_gid, token):
    task = request("GET", f"/tasks/{task_gid}", token, params={"opt_fields": CLEAR_READ_FIELDS})["data"]
    return {f["gid"]: f for f in task.get("custom_fields") or []}


def field_value_label(field):
    if field.get("display_value") not in (None, ""):
        return str(field["display_value"])
    return "(empty)"


def field_is_empty(field):
    return (field.get("display_value") in (None, "")
            and not field.get("enum_value")
            and not field.get("multi_enum_values")
            and field.get("text_value") in (None, "")
            and field.get("number_value") is None
            and not field.get("date_value"))


def read_due(task_gid, token):
    return request("GET", f"/tasks/{task_gid}", token, params={"opt_fields": "due_on,due_at,start_on,start_at"})["data"]


def due_is_empty(task):
    return not task.get("due_on") and not task.get("due_at")


def start_label(task):
    return task.get("start_at") or task.get("start_on")


def memberships(task_gid, token):
    fields = "memberships.project.gid,memberships.project.name,memberships.section.gid,memberships.section.name"
    task = request("GET", f"/tasks/{task_gid}", token, params={"opt_fields": fields})["data"]
    return {m["project"]["gid"]: m for m in task.get("memberships", []) if m.get("project")}


def landed(current, placement):
    membership = current.get(placement["project"])
    if membership is None:
        return False
    return "section" not in placement or (membership.get("section") or {}).get("gid") == placement["section"]


def place_label(membership):
    return f"{membership['project'].get('name')} / {(membership.get('section') or {}).get('name')}"


def cross_post(task_gid, token, placements):
    try:
        before = memberships(task_gid, token)
    except Exception as exc:
        sys.exit(f"nothing cross-posted: could not read {task_url(task_gid)}: {exc}")

    new = [p for p in placements if p["project"] not in before]
    for placement in new:
        try:
            request("POST", f"/tasks/{task_gid}/addProject", token, data={"data": placement})
        except Exception as exc:
            print(f"NOTE: addProject {placement['project']}: {exc}; reading the task to check", file=sys.stderr)

    try:
        after = memberships(task_gid, token)
    except Exception as exc:
        sys.exit(f"UNCERTAIN: could not read {task_url(task_gid)} back: {exc}; "
                 "read the task, then run the same line again, it leaves alone any board the task is on")

    for placement in placements:
        if placement in new:
            continue
        print(f"Already on: {place_label(before[placement['project']])}")
    for placement in new:
        if landed(after, placement):
            print(f"Cross-posted: {place_label(after[placement['project']])}")
    missing = [p["project"] for p in new if not landed(after, p)]
    if missing:
        sys.exit(f"PARTIAL: {task_url(task_gid)} did not land in {', '.join(missing)}; "
                 "fix the cause, then run the same line again, it leaves alone any board the task is on")


def parse_move_section(value: str):
    project, has_section, section = value.partition("=")
    if not (has_section and all(g.isascii() and g.isdigit() for g in (project, section))):
        raise ValueError(f"bad --move-section: {value!r} (want project_gid=section_gid)")
    return {"project": project, "section": section}


def move_section(task_gid, token, move, wrote=False):
    project, section = move["project"], move["section"]
    # After an earlier write in the same call landed, "nothing written" would be false.
    prefix = "section not moved" if wrote else "nothing written"
    try:
        before = memberships(task_gid, token)
        sec = request("GET", f"/sections/{section}", token,
                      params={"opt_fields": "name,project.gid"})["data"]
    except Exception as exc:
        sys.exit(f"{prefix}: could not read {task_url(task_gid)} or section {section}: {exc}")

    if project not in before:
        print(f"REFUSING: task is not in project {project}: use --add-project; {prefix}", file=sys.stderr)
        sys.exit(2)
    if (sec.get("project") or {}).get("gid") != project:
        print(f"REFUSING: section {section} is not in project {project}; {prefix}", file=sys.stderr)
        sys.exit(2)
    if (before[project].get("section") or {}).get("gid") == section:
        print(f"ALREADY in section {section}")
        return

    # addProject on a project that holds the task moves it; a lost response can
    # still have landed, so the read-back decides, not the write.
    try:
        request("POST", f"/tasks/{task_gid}/addProject", token, data={"data": move})
    except Exception as exc:
        print(f"NOTE: addProject {project}: {exc}; reading the task to check", file=sys.stderr)

    try:
        after = memberships(task_gid, token)
    except Exception as exc:
        sys.exit(f"UNCERTAIN: could not read {task_url(task_gid)} back: {exc}; "
                 "read the task, then run the same line again, it does nothing when the task is already there")
    if not landed(after, move):
        sys.exit(f"FAILED: {task_url(task_gid)} is not in section {section} of project {project} after the write; "
                 "fix the cause, then run the same line again")
    print(f"Moved to section {sec.get('name')}")
    print(f"Task: {task_url(task_gid)}")


def read_parent(task_gid, token, fields):
    return request("GET", f"/tasks/{task_gid}", token, params={"opt_fields": fields})["data"]


def parent_label(parent):
    return f"[{parent.get('name')}]({task_url(parent['gid'])})"


def set_parent(task_gid, token, parent_gid, wrote):
    # After a PUT or clear-field ran, "nothing written" would be false.
    prefix = "parent not set" if wrote else "nothing written"
    try:
        task = read_parent(task_gid, token, "parent.gid,parent.name,workspace.gid")
        target = read_parent(parent_gid, token, "name,workspace.gid")
    except Exception as exc:
        sys.exit(f"{prefix}: could not read {task_url(task_gid)} or {task_url(parent_gid)}: {exc}")

    task_ws = (task.get("workspace") or {}).get("gid")
    target_ws = (target.get("workspace") or {}).get("gid")
    if task_ws != target_ws:
        sys.exit(f"REFUSING: {task_url(parent_gid)} is in another workspace; parent not set")

    current = task.get("parent") or {}
    if current.get("gid") == parent_gid:
        print(f"Already a subtask of: [{current.get('name')}]({task_url(parent_gid)})")
        return
    print(f"Parent before: {parent_label(current)}" if current.get("gid") else "Parent before: none")

    try:
        request("POST", f"/tasks/{task_gid}/setParent", token, data={"data": {"parent": parent_gid}})
    except Exception as exc:
        print(f"NOTE: setParent: {exc}; reading the task to check", file=sys.stderr)

    try:
        after = read_parent(task_gid, token, "parent.gid,parent.name")
    except Exception as exc:
        sys.exit(f"UNCERTAIN: could not read {task_url(task_gid)} back: {exc}; "
                 "read the task, then run the same line again, it does nothing when the parent is already set")
    now = after.get("parent") or {}
    if now.get("gid") != parent_gid:
        sys.exit(f"FAILED: {task_url(task_gid)} is not a subtask of {task_url(parent_gid)} after the write; "
                 "fix the cause, then run the same line again")
    print(f"Parent set: {parent_label(now)}")
    print(f"Task: {task_url(task_gid)}")


def remove_projects(task_gid, token, gids):
    fields = "memberships.project.gid,memberships.project.name,parent.gid"
    try:
        before = request("GET", f"/tasks/{task_gid}", token, params={"opt_fields": fields})["data"]
    except Exception as exc:
        sys.exit(f"nothing removed: could not read {task_url(task_gid)}: {exc}")
    names = {m["project"]["gid"]: m["project"].get("name") or m["project"]["gid"]
             for m in before.get("memberships") or [] if m.get("project")}
    present = [g for g in gids if g in names]
    for g in gids:
        if g not in names:
            print(f"Not in project {g}; nothing to do")
    if not present:
        return
    if not (set(names) - set(present)) and not (before.get("parent") or {}).get("gid"):
        print(f"REFUSING: removing would leave {task_url(task_gid)} in no project and with no parent "
              f"(a private orphan task); nothing removed", file=sys.stderr)
        sys.exit(2)

    for g in present:
        try:
            request("POST", f"/tasks/{task_gid}/removeProject", token, data={"data": {"project": g}})
        except Exception as exc:
            print(f"NOTE: removeProject {g}: {exc}; reading the task to check", file=sys.stderr)

    try:
        resp = request("GET", f"/tasks/{task_gid}", token,
                       params={"opt_fields": "memberships.project.gid,memberships.project.name"})
        after = {m["project"]["gid"]: m["project"].get("name") or m["project"]["gid"]
                 for m in (resp or {}).get("data", {}).get("memberships") or [] if m.get("project")}
    except Exception as exc:
        sys.exit(f"UNCERTAIN: could not read {task_url(task_gid)} back: {exc}; "
                 "read the task, then run the same line again, it does nothing for a project already left")
    still = [g for g in present if g in after]
    for g in present:
        if g not in still:
            print(f"Removed from: {names[g]}")
    print("Still in: " + (", ".join(after.values()) or "(no project)"))
    if still:
        sys.exit(f"FAILED: {task_url(task_gid)} is still in {', '.join(still)} after the write; "
                 "fix the cause, then run the same line again")
    print(f"Task: {task_url(task_gid)}")


def tag_names(task_gid, token):
    resp = request("GET", f"/tasks/{task_gid}", token, params={"opt_fields": "tags.gid,tags.name"})
    return {t["gid"]: t.get("name") or t["gid"] for t in (resp or {}).get("data", {}).get("tags") or []}


def add_tags(task_gid, token, gids):
    try:
        before = tag_names(task_gid, token)
    except Exception as exc:
        sys.exit(f"nothing tagged: could not read {task_url(task_gid)}: {exc}")
    for g in gids:
        if g in before:
            print(f"Already tagged: {before[g]}")
    new = [g for g in gids if g not in before]
    for g in new:
        try:
            request("POST", f"/tasks/{task_gid}/addTag", token, data={"data": {"tag": g}})
        except Exception as exc:
            print(f"NOTE: addTag {g}: {exc}; reading the task to check", file=sys.stderr)
    if not new:
        return
    try:
        after = tag_names(task_gid, token)
    except Exception as exc:
        sys.exit(f"UNCERTAIN: could not read {task_url(task_gid)} back: {exc}; "
                 "read the task, then run the same line again, it does nothing for a tag already on it")
    missing = [g for g in new if g not in after]
    landed_names = [after[g] for g in new if g in after]
    if landed_names:
        print("Tagged: " + ", ".join(landed_names))
    if missing:
        sys.exit(f"FAILED: {task_url(task_gid)} is still missing tag {', '.join(missing)} after the write; "
                 "fix the cause, then run the same line again")
    print(f"Task: {task_url(task_gid)}")


def add_followers(task_gid, token, gids):
    """Add followers, then read back. Exit non-zero when one is still missing."""
    try:
        request("POST", f"/tasks/{task_gid}/addFollowers", token, data={"data": {"followers": gids}})
    except Exception as exc:
        print(f"NOTE: addFollowers: {exc}; reading the task to check", file=sys.stderr)
    try:
        resp = request("GET", f"/tasks/{task_gid}", token, params={"opt_fields": "followers.gid,followers.name"})
    except Exception as exc:
        sys.exit(f"UNCERTAIN: could not read {task_url(task_gid)} back: {exc}; "
                 "read the task to see who follows it, then run the same line again, it is safe")
    followers = {f.get("gid"): f.get("name") or f.get("gid")
                 for f in (resp or {}).get("data", {}).get("followers") or []}
    missing = [g for g in gids if g not in followers]
    following = [followers[g] for g in gids if g in followers]
    if following:
        print("Following: " + ", ".join(following))
    if missing:
        sys.exit(f"FAILED: not following {task_url(task_gid)} after the write: {', '.join(missing)}; "
                 "fix the cause, then run the same line again")
    print(f"Task: {task_url(task_gid)}")


def remove_followers(task_gid, token, gids):
    """Remove followers, then read back. Exit non-zero when one is still there."""
    try:
        request("POST", f"/tasks/{task_gid}/removeFollowers", token, data={"data": {"followers": gids}})
    except Exception as exc:
        print(f"NOTE: removeFollowers: {exc}; reading the task to check", file=sys.stderr)
    try:
        resp = request("GET", f"/tasks/{task_gid}", token, params={"opt_fields": "followers.gid"})
    except Exception as exc:
        sys.exit(f"UNCERTAIN: could not read {task_url(task_gid)} back: {exc}; "
                 "read the task to see who follows it")
    followers = {f.get("gid") for f in (resp or {}).get("data", {}).get("followers") or []}
    still = [g for g in gids if g in followers]
    if still:
        sys.exit(f"FAILED: still following {task_url(task_gid)}: {', '.join(still)}")
    print(f"Removed followers from {task_url(task_gid)}: {', '.join(gids)}")


def _resolve_email_workspace(args, token: str, token_kwargs: dict, flag_label: str, hint: str):
    """Return workspace gid for user-email resolution, or None when dry-run cannot read it.

    With alternate credentials that name no profile workspace, or in a live run
    when _asana.WORKSPACE is blank, read the target task's workspace so lookups
    never query an inaccessible or empty default workspace.
    """
    prof_ws = profile_workspace(args)
    if prof_ws:
        return prof_ws
    default_ws = _asana.WORKSPACE
    if default_ws and not token_kwargs:
        return default_ws
    if not token_kwargs and args.dry_run:
        return None
    try:
        resp = request("GET", f"/tasks/{extract_task_gid(args.task)}", token,
                       params={"opt_fields": "workspace.gid"})
        ws = ((resp or {}).get("data") or {}).get("workspace")
        ws_gid = ws.get("gid") if isinstance(ws, dict) else None
        if not ws_gid:
            raise ValueError("the task names no workspace")
        return ws_gid
    except Exception as exc:
        if not args.dry_run:
            sys.exit(f"nothing written: could not read the workspace of {args.task} "
                     f"to resolve {flag_label} ({exc}); {hint}")
        return None


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("task")
    p.add_argument("--assignee")
    p.add_argument("--unassign", action="store_true",
                   help="Clear the assignee (sends assignee: null). Cannot be combined with --assignee.")
    p.add_argument("--due", help="YYYY-MM-DD")
    p.add_argument("--clear-due", action="store_true",
                   help="Remove the due date (sends due_on and due_at as null). Cannot be combined with --due.")
    p.add_argument("--complete", action="store_true")
    p.add_argument("--incomplete", action="store_true")
    p.add_argument("--custom-field", action="append", default=[],
                   help="field_gid=value (repeatable)")
    p.add_argument("--multi-field", action="append", default=[],
                   help="multi-enum field: field_gid=option_gid,option_gid (repeatable; replaces the field's values)")
    p.add_argument("--clear-field", action="append", default=[],
                   help="set an enum, text, number or date field to empty: field_gid (repeatable)")
    p.add_argument("--status-option",
                   help="custom-type status option gid (sets custom_type_status_option)")
    p.add_argument("--add-project", action="append", default=[],
                   help="cross-post: project_gid=section_gid, or project_gid for the project's default section (repeatable)")
    p.add_argument("--move-section",
                   help="move the task to another section of a project it is already in: project_gid=section_gid (once)")
    p.add_argument("--parent",
                   help="make the task a subtask of this task: a gid or Asana task URL (setParent)")
    p.add_argument("--remove-project", action="append", default=[],
                   help="take the task out of this project gid, then read back (repeatable)")
    p.add_argument("--add-tag", action="append", default=[],
                   help="add this tag gid to the task, then read back (repeatable)")
    p.add_argument("--add-follower", action="append", default=[],
                   help="add this user (email or gid) as a follower, then read back (repeatable)")
    p.add_argument("--remove-follower", action="append", default=[],
                   help="remove this user gid from the task's followers, then read back (repeatable)")
    p.add_argument("--name", help="RENAME: blocked without --allow-rename")
    p.add_argument("--allow-rename", action="store_true",
                   help="Override the rename block. Think twice before using this.")
    p.add_argument("--dry-run", action="store_true")
    add_token_args(p)
    _asana.add_approved_arg(p)
    args = p.parse_args()
    token_kwargs = token_request(args)

    if args.name and not args.allow_rename:
        print("REFUSING to rename task: task titles belong to the board's people.",
              file=sys.stderr)
        print("If truly needed, re-run with --allow-rename.", file=sys.stderr)
        sys.exit(2)

    if args.unassign and args.assignee is not None:
        p.error("--unassign cannot be combined with --assignee")

    if args.clear_due and args.due:
        p.error("--clear-due cannot be combined with --due")

    data = {}
    if args.assignee:
        data["assignee"] = args.assignee
    if args.unassign:
        data["assignee"] = None
    if args.due:
        data["due_on"] = args.due
    if args.clear_due:
        # Asana keeps a time in due_at; both must be null to empty the date.
        data["due_on"] = None
        data["due_at"] = None
    if args.complete:
        data["completed"] = True
    if args.incomplete:
        data["completed"] = False
    clear_gids = []
    try:
        for value in args.clear_field:
            gid = parse_clear_field(value)
            if gid not in clear_gids:
                clear_gids.append(gid)
    except ValueError as e:
        p.error(str(e))
    if args.custom_field or args.multi_field or clear_gids:
        cf = {}
        try:
            for pair in args.custom_field:
                gid, value = parse_custom_field(pair)
                cf[gid] = value
            for pair in args.multi_field:
                gid, options = parse_multi_field(pair)
                if gid in cf:
                    raise ValueError(f"field {gid} given in both --custom-field and --multi-field")
                cf[gid] = options
            for gid in clear_gids:
                if gid in cf:
                    raise ValueError(f"field {gid} given in --clear-field and in another field option")
                cf[gid] = None
        except ValueError as e:
            p.error(str(e))
        data["custom_fields"] = cf
    if args.status_option is not None:
        if not (args.status_option.isascii() and args.status_option.isdigit()):
            p.error(f"bad --status-option: {args.status_option!r} (want a numeric option gid)")
        data["custom_type_status_option"] = args.status_option
    if args.name and args.allow_rename:
        data["name"] = args.name

    try:
        placements = [parse_add_project(value) for value in args.add_project]
    except ValueError as e:
        p.error(str(e))

    move = None
    if args.move_section is not None:
        try:
            move = parse_move_section(args.move_section)
        except ValueError as e:
            p.error(str(e))
        if any(pl["project"] == move["project"] for pl in placements):
            p.error("--move-section cannot be combined with --add-project for the same project")

    parent_gid = None
    if args.parent is not None:
        try:
            own_gid = extract_task_gid(args.task)
        except ValueError as e:
            p.error(f"bad task: {e}")
        try:
            parent_gid = extract_task_gid(args.parent)
        except ValueError as e:
            p.error(f"bad --parent: {e}")
        if parent_gid == own_gid:
            p.error("--parent cannot be the task itself")

    removals = []
    for gid in args.remove_project:
        if not (gid.isascii() and gid.isdigit()):
            p.error(f"bad --remove-project: {gid!r} (want a numeric project gid)")
        if gid not in removals:
            removals.append(gid)
        if any(pl["project"] == gid for pl in placements):
            p.error(f"--remove-project {gid} cannot be combined with --add-project for the same project")
        if move and move["project"] == gid:
            p.error(f"--remove-project {gid} cannot be combined with --move-section for the same project")

    for gid in args.remove_follower:
        if not (gid.isascii() and gid.isdigit()):
            p.error(f"bad --remove-follower: {gid!r} (want a numeric user gid)")

    follower_values = []
    for value in args.add_follower:
        value = str(value).strip()
        if not ((value.isascii() and value.isdigit()) or "@" in value):
            p.error(f"bad --add-follower: {value!r} (want an email or a numeric user gid)")
        if value.lower() not in [v.lower() for v in follower_values]:
            follower_values.append(value)
    for value in follower_values:
        if value in args.remove_follower:
            p.error(f"--add-follower {value} cannot be combined with --remove-follower for the same user")

    tags = []
    for gid in args.add_tag:
        if not (gid.isascii() and gid.isdigit()):
            p.error(f"bad --add-tag: {gid!r} (want a numeric tag gid)")
        if gid not in tags:
            tags.append(gid)

    if (not data and not placements and not move and not parent_gid and not removals
            and not args.remove_follower and not follower_values and not tags):
        p.error("nothing to update (provide at least one field)")

    # Email lookups (--assignee and --add-follower) share one token + workspace lookup.
    # In a dry run no read failure is fatal: say it resolves at send and go on.
    shared_token = None
    email_ws = None
    ws_failed_dry = False

    def resolve_token_and_ws(token_err_label: str, ws_err_label: str, hint: str):
        nonlocal shared_token, email_ws, ws_failed_dry
        if shared_token is None:
            try:
                shared_token = fetch_token(**token_kwargs)
            except (subprocess.CalledProcessError, OSError, SystemExit) as exc:
                if not args.dry_run:
                    sys.exit(f"nothing written: could not read the token to resolve "
                             f"{token_err_label}: {exc}")
                return None, None
        if email_ws is None and not ws_failed_dry:
            email_ws = _resolve_email_workspace(args, shared_token, token_kwargs, ws_err_label, hint)
            if email_ws is None:
                ws_failed_dry = True
        return (None, None) if ws_failed_dry else (shared_token, email_ws)

    if "@" in (args.assignee or ""):
        assignee_token, assignee_ws = resolve_token_and_ws(
            f"{args.assignee!r}", "--assignee email", "pass a user gid")
        if assignee_token is not None:
            try:
                data["assignee"] = resolve_user_gid(args.assignee, assignee_token, assignee_ws)
                if args.dry_run:
                    print(f"Assignee: {args.assignee} -> {data['assignee']}")
            except (Exception, SystemExit) as exc:
                if not args.dry_run:
                    reason = (str(exc) if isinstance(exc, SystemExit)
                              else f"lookup failed ({type(exc).__name__})")
                    sys.exit(f"nothing written: could not resolve {args.assignee!r}: {reason}")
                # An unknown user is a refusal live; a failed lookup is not known yet.
                if isinstance(exc, SystemExit):
                    print(f"Assignee: {args.assignee} -> UNKNOWN (live run refuses)")
                    data["assignee"] = "UNKNOWN"
        if args.dry_run and "@" in str(data.get("assignee", "@")):
            print(f"Assignee: {args.assignee} -> (resolved at send)")

    # Follower emails are resolved to gids (reads) before any write, like --follower
    # on create_task.py. In a dry run no read failure is fatal: say it resolves at send.
    follower_gids = []
    if follower_values:
        lookup_token, follower_ws = ((None, None) if not any("@" in v for v in follower_values)
                                     else resolve_token_and_ws(
                                         "--add-follower", "--add-follower emails", "pass follower gids"))
        for value in follower_values:
            if "@" not in value:
                gid = value
            elif lookup_token is None:
                gid = f"{value} (resolved at send)"
            else:
                try:
                    gid = resolve_user_gid(value, lookup_token, follower_ws)
                except (Exception, SystemExit) as exc:
                    if not args.dry_run:
                        reason = (str(exc) if isinstance(exc, SystemExit)
                                  else f"lookup failed ({type(exc).__name__})")
                        sys.exit(f"nothing written: could not resolve {value!r}: {reason}")
                    gid = f"{value} (UNRESOLVED: a live run refuses)"
            if gid not in follower_gids:
                follower_gids.append(gid)
        for g in follower_gids:
            if g in args.remove_follower:
                p.error(f"--add-follower {g} cannot be combined with --remove-follower for the same user")

    payload = {"data": data}
    if args.dry_run:
        out = dict(payload)
        if follower_gids:
            out["add_followers"] = follower_gids
        if args.remove_follower:
            out["remove_followers"] = args.remove_follower
        if placements:
            out["add_project"] = placements
        if move:
            out["move_section"] = move
        if removals:
            out["remove_project"] = removals
        if tags:
            out["add_tag"] = tags
        if parent_gid:
            out["set_parent"] = {"parent": parent_gid}
        print(json.dumps(out, indent=2))
        return

    _asana.write_gate(args)
    task_gid = extract_task_gid(args.task)
    try:
        token = shared_token or fetch_token(**token_kwargs)
    except subprocess.CalledProcessError as exc:
        sys.exit(f"nothing written: could not read secret "
                 f"{token_kwargs.get('secret_name', 'default')!r}: "
                 f"{(exc.stderr or '').strip() or exc}")
    if clear_gids:
        try:
            before = read_custom_fields(task_gid, token)
        except Exception as exc:
            sys.exit(f"nothing written: could not read {task_url(task_gid)}: {exc}")
        absent = [g for g in clear_gids if g not in before]
        if absent:
            sys.exit(f"REFUSING: {', '.join(absent)} is not a custom field on {task_url(task_gid)}; nothing written")
        for g in clear_gids:
            print(f"Clearing {before[g].get('name')} ({g}); old value: {field_value_label(before[g])}")
    clearing_due = False
    if args.clear_due:
        try:
            old = read_due(task_gid, token)
        except Exception as exc:
            sys.exit(f"nothing written: could not read {task_url(task_gid)}: {exc}")
        if due_is_empty(old):
            print("No due date; nothing to do")
            data.pop("due_on", None)
            data.pop("due_at", None)
        else:
            clearing_due = True
            print(f"Clearing due date; old due_on: {old.get('due_on')}, old due_at: {old.get('due_at')}")
            if start_label(old):
                # Live-tested 2026-11-20: Asana removes the start date with the due date.
                print(f"Asana also removes the start date; old start: {start_label(old)}")
        payload = {"data": data}
    if data:
        resp = request("PUT", f"/tasks/{task_gid}", token, data=payload)
        print(f"Updated {task_url(task_gid)}")
        name = (resp or {}).get("data", {}).get("name")
        if name:
            print(f"Task: [{name}]({task_url(task_gid)})")
    if clearing_due:
        try:
            now = read_due(task_gid, token)
        except Exception as exc:
            sys.exit(f"UNCERTAIN: could not read {task_url(task_gid)} back: {exc}; "
                     "read the task to see whether the due date is gone")
        if not due_is_empty(now):
            sys.exit(f"FAILED: {task_url(task_gid)} still has a due date after the write "
                     f"(due_on: {now.get('due_on')}, due_at: {now.get('due_at')}); "
                     "fix the cause, then run the same line again")
        print("Cleared: no due date now")
        if start_label(now):
            print(f"Start date still set: {start_label(now)}")
    if clear_gids:
        try:
            after = read_custom_fields(task_gid, token)
        except Exception as exc:
            sys.exit(f"UNCERTAIN: could not read {task_url(task_gid)} back: {exc}; "
                     "read the task to see whether the field is empty")
        still_set = [g for g in clear_gids if g not in after or not field_is_empty(after[g])]
        for g in clear_gids:
            if g not in still_set:
                print(f"Cleared: {after[g].get('name')} ({g}) is now empty")
        if still_set:
            sys.exit(f"FAILED: still set after the write on {task_url(task_gid)}: {', '.join(still_set)}")
    if parent_gid:
        set_parent(task_gid, token, parent_gid, wrote=bool(data))
    if placements:
        cross_post(task_gid, token, placements)
    if move:
        move_section(task_gid, token, move, wrote=bool(data) or bool(parent_gid) or bool(placements))
    if removals:
        remove_projects(task_gid, token, removals)
    if tags:
        add_tags(task_gid, token, tags)
    if follower_gids:
        add_followers(task_gid, token, follower_gids)
    if args.remove_follower:
        remove_followers(task_gid, token, args.remove_follower)


if __name__ == "__main__":
    main()
