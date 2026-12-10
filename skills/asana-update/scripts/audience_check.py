#!/usr/bin/env python3
"""Who will see a comment or a new task? Read-only audience check.

    audience_check.py task <task_url_or_gid> [--list]
    audience_check.py new [--project GID]... [--parent TASK] [--assignee EMAIL|GID]
                          [--follower EMAIL|GID]... [--workspace GID]

`post_comment.py <task> --audience` and `create_task.py ... --audience` run the same check.

It lists every person who can see the task or the new task: the assignee, the followers, the
owner, members and followers of each project the task is in (plus the whole team for a project
private to its team, and every active non-guest member of the workspace for a project public to
the workspace; any other or unknown project visibility fails closed), and the same for each
parent task up to the root. Each person is labelled by email domain (`internal_domains` in
~/.claude/asana-update.config.json) and checked for guest status in the workspace. It sends GET
requests only.

Output (never an email):
    Audience: internal (N)                  exit 0: every person is an internal account
    EXTERNAL: <count> (<domains>)           exit 3: any external domain, guest, person with no readable
                                            email, or failed lookup (it fails closed)
    Identity: agent | PERSON                the token's account: an agent account or a person's own login
With --list it also prints one line per person: the name (hidden when it holds an @ or a control
character) and internal, external, guest or unresolved.

Exit codes: 0 internal under an agent token, 3 external or unverifiable, 4 internal but the token
is a person's own login (or unknown), 2 bad input or an unreadable secret. Only exit 0 allows a post
without a go. `post_comment.py --internal-no-go` and `create_task.py --internal-no-go` run this check
inside the live command, against the same target, and refuse unless it exits 0.

Limits: a project the token cannot see is not listed, and an unreadable membership fails closed. The
token must belong to an agent account that is a member of the workspace with access to the boards in use.
An agent is a gid in `agent_user_gids` in ~/.claude/asana-update.config.json.
"""

import argparse
import importlib.util
import os
import re
import subprocess
import sys
import urllib.parse

import _asana


def _load_audience():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_audience.py")
    spec = importlib.util.spec_from_file_location("_audience", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_audience = _load_audience()

MAX_PARENTS = 12
MAX_PAGES = 200
USER_FIELDS = "gid,name,email"
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _safe_name(name):
    """A name that is safe to print: an email-like or control-character name is hidden."""
    name = str(name or "?")
    if "@" in name or _CONTROL_RE.search(name):
        return "(name hidden)"
    return name[:60]


def is_agent_gid(gid):
    """True when `gid` is in `agent_user_gids` in the config.
    A display name is never enough (anyone can name themselves "X (Agent)")."""
    gid = str(gid or "").strip()
    if not gid:
        return False
    listed = [str(g) for g in (_asana.AGENT_USER_GIDS or [])]
    return gid in listed


def _new_person(obj):
    return {"gid": str(obj.get("gid") or ""), "email": obj.get("email") or None,
            "name": obj.get("name") or "?", "guest": False, "membership_checked": False,
            "agent": is_agent_gid(obj.get("gid"))}


class Reader:
    """Collects people and failures. `request` is injectable for tests."""

    def __init__(self, token, request=None, workspace=""):
        self.token = token
        self.request = request or _asana.request
        self.workspace = workspace
        self.people = {}      # gid (or lower-case email when the gid is unknown) -> person dict
        self.failures = []
        self._seen_tasks = set()
        self._seen_projects = set()
        self._seen_teams = set()
        self._guest_cache = {}
        self._workspace_read = False

    def _fail(self, path, exc):
        self.failures.append(f"could not read {path.strip('/').split('/')[0]} ({type(exc).__name__})")

    def get(self, path, params=None, expect=dict):
        """The `data` of one GET, or None after a recorded failure."""
        try:
            data = self.request("GET", path, self.token, params=params)["data"]
            if not isinstance(data, expect):
                raise ValueError("unexpected data")
            return data
        except BaseException as exc:
            if isinstance(exc, KeyboardInterrupt):
                raise
            self._fail(path, exc)
        return None

    def get_all(self, path, params):
        """Every row of a paginated list, or None after a recorded failure."""
        rows, params = [], dict(params, limit=100)
        for _ in range(MAX_PAGES):
            try:
                resp = self.request("GET", path, self.token, params=dict(params))
                page = resp["data"]
                if not isinstance(page, list):
                    raise ValueError("not a list")
            except BaseException as exc:
                if isinstance(exc, KeyboardInterrupt):
                    raise
                self._fail(path, exc)
                return None
            rows.extend(page)
            nxt = resp.get("next_page")
            if not nxt:
                return rows
            params["offset"] = nxt.get("offset")
        self.failures.append("a list was too long to read")
        return None

    def add_user(self, obj):
        """Add one user object (a compact user with gid, maybe name and email)."""
        if obj is None:
            return
        if not isinstance(obj, dict) or not (obj.get("gid") or obj.get("email")):
            self.failures.append("a reader could not be identified")
            return
        key = str(obj.get("gid") or "") or str(obj.get("email")).lower()
        if key not in self.people:
            self.people[key] = _new_person(obj)

    def add_spec(self, spec):
        """Add a person given as an email or a gid (an --assignee or --follower value)."""
        spec = str(spec).strip()
        if not spec:
            return
        user = self.get("/users/" + urllib.parse.quote(spec, safe="@"), {"opt_fields": USER_FIELDS})
        if user:
            self.add_user(user)
            return
        self.people.setdefault(spec.lower(), _new_person(
            {"gid": "", "email": spec if "@" in spec else None}))

    def read_task(self, gid, depth=0):
        if gid in self._seen_tasks:
            return
        self._seen_tasks.add(gid)
        if depth > MAX_PARENTS:
            self.failures.append("parent chain longer than 12")
            return
        fields = ("workspace.gid,parent.gid,assignee.gid,assignee.name,assignee.email,"
                  "followers.gid,followers.name,followers.email,memberships.project.gid")
        task = self.get(f"/tasks/{gid}", {"opt_fields": fields})
        if not task:
            self.failures.append("could not read task (empty)")
            return
        if not self.workspace:
            self.workspace = str((task.get("workspace") or {}).get("gid") or "")
        self.add_user(task.get("assignee"))
        for user in task.get("followers") or []:
            self.add_user(user)
        for membership in task.get("memberships") or []:
            project = (membership or {}).get("project") if isinstance(membership, dict) else None
            if isinstance(project, dict) and project.get("gid"):
                self.read_project(str(project["gid"]))
            else:
                self.failures.append("a project of this task is hidden from the token")
        parent = (task.get("parent") or {}).get("gid")
        if parent:
            self.read_task(str(parent), depth + 1)

    def read_project(self, gid):
        if gid in self._seen_projects:
            return
        self._seen_projects.add(gid)
        fields = ("workspace.gid,privacy_setting,team.gid,owner.gid,owner.name,owner.email,"
                  "members.gid,members.name,members.email,followers.gid,followers.name,followers.email")
        project = self.get(f"/projects/{gid}", {"opt_fields": fields})
        if not project:
            self.failures.append("could not read project (empty)")
            return
        if not self.workspace:
            self.workspace = str((project.get("workspace") or {}).get("gid") or "")
        self.add_user(project.get("owner"))
        for key in ("members", "followers"):
            for user in project.get(key) or []:
                self.add_user(user)
        privacy = project.get("privacy_setting")
        if privacy == "private":
            return
        if privacy == "public_to_workspace":
            self.read_workspace_members()
        elif privacy == "private_to_team" and (project.get("team") or {}).get("gid"):
            self.read_team(str(project["team"]["gid"]))
        else:
            self.failures.append("project visibility unknown")

    def read_workspace_members(self):
        """Everyone who can open a project that is public to the workspace."""
        if not self.workspace:
            self.failures.append("workspace unknown")
            return
        if self._workspace_read:
            return
        self._workspace_read = True
        rows = self.get_all(f"/workspaces/{self.workspace}/workspace_memberships",
                            {"opt_fields": "user.gid,user.name,user.email,is_guest,is_active"})
        readers = 0
        for row in rows or []:
            if not isinstance(row, dict) or row.get("is_active") is False:
                continue
            if not isinstance(row.get("is_guest"), bool):
                self.failures.append("guest status unknown for a workspace member")
                continue
            if row["is_guest"]:
                continue
            user = row.get("user")
            if not isinstance(user, dict):
                self.failures.append("a workspace member could not be identified")
                continue
            readers += 1
            self.add_user(user)
            person = self.people.get(str(user.get("gid") or ""))
            if person is not None:
                person["membership_checked"] = True
        if rows is not None and not readers:
            self.failures.append("the workspace member list held no active member")

    def read_team(self, team):
        if team in self._seen_teams:
            return
        self._seen_teams.add(team)
        for user in self.get_all(f"/teams/{team}/users", {"opt_fields": "gid,name,email"}) or []:
            self.add_user(user)

    def settle(self, domains):
        """Fill each missing email, then check guest status of every internal-domain person."""
        for person in self.people.values():
            if not person["email"] and person["gid"]:
                user = self.get(f"/users/{person['gid']}", {"opt_fields": USER_FIELDS})
                if isinstance(user, dict):
                    person["email"] = user.get("email") or None
        for person in self.people.values():
            if _audience.classify(person, domains) == "internal":
                person["guest"] = self._is_guest(person)
        return list(self.people.values())

    def _is_guest(self, person):
        """True when the person is a guest, or when guest status cannot be read (fail closed)."""
        if person.get("membership_checked"):
            return person["guest"]
        gid = person["gid"]
        if not gid or not self.workspace:
            self.failures.append("guest status unknown: no user or workspace gid")
            return True
        if gid in self._guest_cache:
            return self._guest_cache[gid]
        rows = self.get(f"/users/{gid}/workspace_memberships",
                        {"opt_fields": "workspace.gid,is_guest,is_active", "limit": 100}, expect=list)
        guest = True
        if rows is not None:
            mine = [r for r in rows if isinstance(r, dict)
                    and str((r.get("workspace") or {}).get("gid")) == self.workspace] \
                if isinstance(rows, list) else []
            if mine and isinstance(mine[0].get("is_guest"), bool):
                guest = mine[0]["is_guest"]
            else:
                self.failures.append("guest status unknown: no membership row for the workspace")
        self._guest_cache[gid] = guest
        return guest


def identity(token, request=None):
    """(is_agent, line): `Identity: agent` only when the token's gid is in agent_user_gids;
    `Identity: PERSON` for a person's own login, an agent not in the list, or an unreadable account."""
    request = request or _asana.request
    try:
        me = request("GET", "/users/me", token, params={"opt_fields": "gid,name,email"})["data"]
        agent = is_agent_gid(me.get("gid"))
    except BaseException as exc:
        if isinstance(exc, KeyboardInterrupt):
            raise
        return False, "Identity: PERSON (could not read the token's account: show the post first)"
    if agent:
        return True, "Identity: agent"
    return False, ("Identity: PERSON (not an account in agent_user_gids: a person's own login, "
                   "or an agent missing from that list; show the post first)")


def report(reader, domains, list_people=False, token=None, request=None):
    people = reader.settle(domains)
    code, line = _audience.summarize(people, list(dict.fromkeys(reader.failures)), domains)
    print(line)
    for failure in dict.fromkeys(reader.failures):
        print(f"  not verified: {failure}")
    if list_people:
        for person in people:
            print(f"  {_safe_name(person['name'])}: {_audience.classify(person, domains)}")
    if token is not None:
        is_agent, line = identity(token, request)
        print(line)
        code = _audience.with_identity(code, is_agent)
        if code == _audience.EXIT_PERSON:
            print("  exit 4: the audience is internal but the post would not go as an agent")
    return code


_PROFILE_URL_RE = re.compile(r"app\.asana\.com/(?:\d+/)*profile/\d+", re.IGNORECASE)
_ANCHOR_GID_RE = re.compile(r"""data-asana-gid\s*=\s*["'](\d+)["']""", re.IGNORECASE)
_ANCHOR_EMAIL_RE = re.compile(r"""data-asana-email\s*=\s*["']([^"']+)["']""", re.IGNORECASE)


def body_people(body):
    """(people, failures) a comment or description body would notify."""
    body = body or ""
    people = list(dict.fromkeys(_ANCHOR_GID_RE.findall(body) + _ANCHOR_EMAIL_RE.findall(body)))
    failures = ["the body links a person's profile: its readers cannot be checked"] \
        if _PROFILE_URL_RE.search(body) else []
    return people, failures


def _task_gid(value, reader):
    try:
        return _asana.extract_task_gid(value)
    except ValueError:
        reader.failures.append("not a task gid or URL")
        return None


def run_task(task, token, extra_people=(), list_people=False, request=None, extra_failures=()):
    """The audience of an existing task (plus `extra_people`: emails or gids a body would
    @mention). Returns the exit code."""
    domains = _audience.internal_domains(_asana.CONFIG)
    reader = Reader(token, request)
    gid = _task_gid(task, reader)
    if gid:
        reader.read_task(gid)
    reader.failures.extend(extra_failures)
    for spec in extra_people:
        reader.add_spec(spec)
    return report(reader, domains, list_people, token, request)


def run_new(projects=(), parent=None, assignee=None, followers=(), workspace="", token=None,
            list_people=False, request=None, blocked_reason=None, extra_people=(), extra_failures=()):
    """The audience of a task that does not exist yet."""
    domains = _audience.internal_domains(_asana.CONFIG)
    reader = Reader(token, request, workspace=str(workspace or ""))
    if blocked_reason:
        reader.failures.append(blocked_reason)
    reader.failures.extend(extra_failures)
    for project in projects:
        reader.read_project(str(project))
    if parent:
        gid = _task_gid(parent, reader)
        if gid:
            reader.read_task(gid)
    for spec in ([assignee] if assignee else []) + list(followers) + list(extra_people):
        reader.add_spec(spec)
    if not projects and not parent and not blocked_reason:
        reader.failures.append("no project or parent named: the new task's board is unknown")
    return report(reader, domains, list_people, token, request)


def _token(args):
    kwargs = _asana.token_request(args)
    try:
        return _asana.fetch_token(**kwargs)
    except subprocess.CalledProcessError as exc:
        sys.exit(f"could not read secret {kwargs.get('secret_name', 'default')!r}: "
                 f"{(exc.stderr or '').strip() or exc}")
    except OSError as exc:
        sys.exit(f"could not read the token ({type(exc).__name__}): {exc}")


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    pt = sub.add_parser("task", help="the audience of an existing task")
    pt.add_argument("task")
    pn = sub.add_parser("new", help="the audience of a task about to be created")
    pn.add_argument("--project", action="append", default=[])
    pn.add_argument("--parent")
    pn.add_argument("--assignee")
    pn.add_argument("--follower", action="append", default=[])
    pn.add_argument("--workspace", default="")
    for sp in (pt, pn):
        sp.add_argument("--list", action="store_true", help="print one line per person (no emails)")
        _asana.add_token_args(sp)
    args = p.parse_args(argv)
    token = _token(args)
    if args.cmd == "task":
        return run_task(args.task, token, list_people=args.list)
    return run_new(args.project, args.parent, args.assignee, args.follower, args.workspace,
                   token, args.list)


if __name__ == "__main__":
    sys.exit(main())
