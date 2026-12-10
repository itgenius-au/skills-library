"""The audience check: who will see a comment or a new task. No network: `request` is a fake board.

Positive control: a task with one external guest must exit 3 and name the domain, never an email.
"""
import hashlib
import sys
from pathlib import Path

import pytest

import _asana
import _audience
import audience_check
import create_task
import post_comment

WS = "1200000000000000"
TASK = "1210000000000003"
PARENT = "1210000000000002"
PROJ = "1200000000000010"
PROJ2 = "1200000000000011"


def board(users=None, tasks=None, projects=None, guests=None, fail=(), memberships=None,
          ws_members=None, teams=None, endless_pages=False):
    """A request function over a tiny in-memory Asana. `guests` is a set of gids that are guests;
    `fail` is a set of path prefixes that raise; `memberships` maps a gid to the workspace
    membership rows the fake returns for that user; `ws_members` is the workspace membership list;
    `teams` maps a team gid to its user gids. A project's `privacy` defaults to "private"."""
    users = users or {}
    calls = []

    def user_obj(gid, full=False):
        u = users[gid]
        show = "email" in u and (full or not u.get("compact_hidden"))
        return {"gid": gid, "name": u["name"], **({"email": u["email"]} if show else {})}

    def request(method, path, token, data=None, params=None):
        calls.append((method, path))
        assert method == "GET", "the audience check must only read"
        if any(path.startswith(p) for p in fail):
            raise RuntimeError("boom")
        if path == "/users/me":
            return {"data": users["me"]}
        if path.startswith("/users/") and path.endswith("/workspace_memberships"):
            gid = path.split("/")[2]
            if memberships and gid in memberships:
                return {"data": memberships[gid]}
            return {"data": [{"workspace": {"gid": WS}, "is_guest": gid in (guests or set()),
                              "is_active": True}]}
        if path == f"/workspaces/{WS}/workspace_memberships":
            rows = [g if isinstance(g, dict) else
                    {"user": user_obj(g), "is_guest": g in (guests or set()), "is_active": True}
                    for g in (ws_members if ws_members is not None else [])]
            resp = {"data": rows}
            if endless_pages:
                resp["next_page"] = {"offset": "again"}
            return resp
        if path.startswith("/teams/") and path.endswith("/users"):
            return {"data": [user_obj(g) for g in (teams or {}).get(path.split("/")[2], [])]}
        if path.startswith("/users/"):
            key = path.split("/")[2]
            for gid, u in users.items():
                if key == gid or key == u.get("email"):
                    return {"data": {**user_obj(gid, full=True)}}
            raise RuntimeError("404")
        if path.startswith("/tasks/"):
            t = tasks[path.split("/")[2]]
            return {"data": {
                "workspace": {"gid": WS},
                "parent": {"gid": t["parent"]} if t.get("parent") else None,
                "assignee": user_obj(t["assignee"]) if t.get("assignee") else None,
                "followers": [user_obj(g) for g in t.get("followers", [])],
                "memberships": [{"project": {"gid": g}} for g in t.get("projects", [])]}}
        if path.startswith("/projects/"):
            pr = projects[path.split("/")[2]]
            return {"data": {
                "workspace": {"gid": WS},
                "privacy_setting": pr.get("privacy", "private"),
                "team": {"gid": "T1"},
                "owner": user_obj(pr["owner"]) if pr.get("owner") else None,
                "members": [user_obj(g) for g in pr.get("members", [])],
                "followers": [user_obj(g) for g in pr.get("followers", [])]}}
        raise AssertionError(f"unexpected read {path}")

    request.calls = calls
    return request


USERS = {
    "1": {"name": "Ann Staff", "email": "ann@example.com"},
    "2": {"name": "Bob Staff", "email": "Bob@Example.com"},
    "3": {"name": "Cy Customer", "email": "cy@example.org"},
    "4": {"name": "Dee Guest", "email": "dee@example.com"},
    "5": {"name": "No Email"},
    "6": {"name": "Lookalike", "email": "x@" + "example.com.invalid"},
    "7": {"name": "Prefix", "email": "x@" + "evilexample.invalid"},
    "10": {"name": "Worker (Building Agent)"},
    "11": {"name": "Rogue (Agent)", "email": "rogue@example.org"},
    "12": {"name": "Plain Person No Email"},
    "me": {"gid": "9", "name": "AgentBot (Service Agent)", "email": "bot@example.com"},
}


@pytest.fixture(autouse=True)
def agent_accounts(monkeypatch):
    """The agent accounts of this fake workspace: the token's own (gid 9) and Worker (gid 10)."""
    monkeypatch.setattr(_asana, "AGENT_USER_GIDS", ["9", "10"])
    monkeypatch.setattr(_asana, "CONFIG", {"internal_domains": ["example.com"]})


def run(request, **kw):
    return audience_check.run_task(kw.pop("task", TASK), "TOK", request=request, **kw)


def ok_board(**extra):
    tasks = {TASK: {"assignee": "1", "followers": ["1", "2"], "projects": [PROJ]}}
    projects = {PROJ: {"owner": "1", "members": ["1", "2"], "followers": ["2"]}}
    return board(USERS, tasks, projects, **extra)


def test_all_internal_exits_0_and_counts_people(capsys):
    req = ok_board()
    assert run(req) == 0
    out = capsys.readouterr().out
    assert "Audience: internal (2)" in out
    assert "Identity: agent" in out
    assert "@" not in out


def test_positive_control_an_external_guest_exits_3(capsys):
    tasks = {TASK: {"assignee": "1", "followers": ["1", "3"], "projects": [PROJ]}}
    req = board(USERS, tasks, {PROJ: {"owner": "1", "members": ["1"]}})
    assert run(req) == 3
    out = capsys.readouterr().out
    assert "EXTERNAL: 1 (example.org)" in out
    assert "@" not in out and "cy@" not in out.lower()


def test_a_guest_with_an_internal_email_exits_3(capsys):
    tasks = {TASK: {"assignee": "1", "followers": ["4"], "projects": []}}
    req = board(USERS, tasks, {}, guests={"4"})
    assert run(req) == 3
    assert "EXTERNAL: 1 (guest)" in capsys.readouterr().out


def test_an_external_project_member_exits_3_even_when_the_task_is_clean(capsys):
    tasks = {TASK: {"assignee": "1", "followers": ["1"], "projects": [PROJ]}}
    req = board(USERS, tasks, {PROJ: {"members": ["1", "3"]}})
    assert run(req) == 3
    assert "example.org" in capsys.readouterr().out


def test_a_project_follower_and_owner_count(capsys):
    tasks = {TASK: {"assignee": "1", "projects": [PROJ]}}
    req = board(USERS, tasks, {PROJ: {"owner": "3"}})
    assert run(req) == 3
    req = board(USERS, tasks, {PROJ: {"followers": ["3"]}})
    assert run(req) == 3


def test_a_parent_task_and_its_projects_are_read(capsys):
    tasks = {TASK: {"assignee": "1", "parent": PARENT},
             PARENT: {"followers": ["3"], "projects": [PROJ2]}}
    req = board(USERS, tasks, {PROJ2: {"members": ["1"]}})
    assert run(req) == 3
    assert any(c[1] == f"/tasks/{PARENT}" for c in req.calls)
    assert any(c[1] == f"/projects/{PROJ2}" for c in req.calls)


@pytest.mark.parametrize("failing", ["/projects/", "/tasks/", "/users/1/workspace_memberships"])
def test_a_failed_lookup_fails_closed(capsys, failing):
    req = ok_board(fail=(failing,))
    assert run(req) == 3
    assert "lookup-failed" in capsys.readouterr().out


def test_a_person_with_no_readable_email_is_unresolved(capsys):
    tasks = {TASK: {"assignee": "1", "followers": ["5"]}}
    req = board(USERS, tasks, {})
    assert run(req) == 3
    assert "unresolved" in capsys.readouterr().out


@pytest.mark.parametrize("who", ["6", "7"])
def test_lookalike_domains_are_external(capsys, who):
    tasks = {TASK: {"assignee": "1", "followers": [who]}}
    assert run(board(USERS, tasks, {})) == 3


def test_an_agent_service_account_without_an_email_is_internal(capsys):
    tasks = {TASK: {"assignee": "1", "followers": ["10"]}}
    assert run(board(USERS, tasks, {})) == 0
    assert "Audience: internal (2)" in capsys.readouterr().out


def test_an_agent_named_account_with_an_outside_email_is_external(capsys):
    tasks = {TASK: {"assignee": "1", "followers": ["11"]}}
    assert run(board(USERS, tasks, {})) == 3


def test_an_agent_named_account_without_an_email_that_is_not_listed_is_unresolved(capsys):
    users = {**USERS, "15": {"name": "Fake (Engineering Agent)"}}
    tasks = {TASK: {"assignee": "1", "followers": ["15"]}}
    assert run(board(users, tasks, {})) == 3
    assert "unresolved" in capsys.readouterr().out


def test_a_task_in_a_project_the_token_cannot_see_fails_closed(capsys):
    def req(method, path, token, data=None, params=None):
        if path.startswith("/tasks/"):
            return {"data": {"workspace": {"gid": WS}, "assignee": {"gid": "1", "name": "Ann",
                    "email": "ann@example.com"}, "memberships": [{"section": {"gid": "5"}}]}}
        return ok_board()(method, path, token, data, params)
    assert audience_check.run_task(TASK, "TOK", request=req) == 3
    assert "hidden from the token" in capsys.readouterr().out


def test_a_person_without_an_email_is_not_taken_for_an_agent(capsys):
    tasks = {TASK: {"assignee": "1", "followers": ["12"]}}
    assert run(board(USERS, tasks, {})) == 3
    assert "unresolved" in capsys.readouterr().out


def test_an_empty_read_fails_closed(capsys):
    tasks = {TASK: {}}
    assert run(board(USERS, tasks, {})) == 3
    assert "empty-read" in capsys.readouterr().out


def test_a_body_mention_of_an_outsider_is_in_the_audience(capsys):
    req = ok_board()
    assert run(req, extra_people=["cy@example.org"]) == 3
    assert "example.org" in capsys.readouterr().out


def test_the_check_reads_only_never_writes():
    req = ok_board()
    run(req)
    assert {m for m, _ in req.calls} == {"GET"}


def test_a_persons_own_login_is_named_person_and_exits_4(capsys):
    users = {**USERS, "me": {"gid": "1", "name": "Ann Staff", "email": "ann@example.com"}}
    tasks = {TASK: {"assignee": "1"}}
    assert run(board(users, tasks, {})) == 4
    out = capsys.readouterr().out
    assert "Identity: PERSON" in out and "Audience: internal" in out


def test_an_external_audience_still_exits_3_under_a_person_login(capsys):
    users = {**USERS, "me": {"gid": "1", "name": "Ann Staff", "email": "ann@example.com"}}
    tasks = {TASK: {"assignee": "1", "followers": ["3"]}}
    assert run(board(users, tasks, {})) == 3


def test_a_token_named_agent_but_not_in_the_list_is_a_person(capsys):
    users = {**USERS, "me": {"gid": "77", "name": "Mallory (Agent)", "email": "m@example.com"}}
    tasks = {TASK: {"assignee": "1"}}
    assert run(board(users, tasks, {})) == 4
    assert "Identity: PERSON" in capsys.readouterr().out


def test_an_unreadable_token_account_is_a_person(capsys):
    req = ok_board(fail=("/users/me",))
    assert run(req) == 4


def test_list_prints_names_and_kinds_without_emails(capsys):
    tasks = {TASK: {"assignee": "1", "followers": ["3"]}}
    run(board(USERS, tasks, {}), list_people=True)
    out = capsys.readouterr().out
    assert "Cy Customer: external" in out and "Ann Staff: internal" in out
    assert "@" not in out


# --- project visibility, guest defaults, odd replies ---------------------------------------

def test_a_project_public_to_the_workspace_reads_every_active_non_guest_member(capsys):
    tasks = {TASK: {"assignee": "1", "projects": [PROJ]}}
    projects = {PROJ: {"members": ["1"], "privacy": "public_to_workspace"}}
    req = board(USERS, tasks, projects, ws_members=["1", "2"])
    assert run(req) == 0
    assert "Audience: internal (2)" in capsys.readouterr().out
    req = board(USERS, tasks, projects, ws_members=["1", "2", "3"])      # a full member outside the company
    assert run(req) == 3
    assert "example.org" in capsys.readouterr().out


def test_a_workspace_guest_is_not_a_reader_of_a_project_public_to_the_workspace(capsys):
    tasks = {TASK: {"assignee": "1", "projects": [PROJ]}}
    projects = {PROJ: {"members": ["1"], "privacy": "public_to_workspace"}}
    req = board(USERS, tasks, projects, ws_members=["1", "3"], guests={"3"})
    assert run(req) == 0


def test_a_project_private_to_its_team_reads_the_team(capsys):
    tasks = {TASK: {"assignee": "1", "projects": [PROJ]}}
    projects = {PROJ: {"members": ["1"], "privacy": "private_to_team"}}
    assert run(board(USERS, tasks, projects, teams={"T1": ["1", "2"]})) == 0
    assert run(board(USERS, tasks, projects, teams={"T1": ["1", "3"]})) == 3


@pytest.mark.parametrize("privacy", [None, "something_new"])
def test_an_unknown_project_visibility_fails_closed(capsys, privacy):
    tasks = {TASK: {"assignee": "1", "projects": [PROJ]}}
    projects = {PROJ: {"members": ["1"], "privacy": privacy}}
    assert run(board(USERS, tasks, projects)) == 3
    assert "project visibility unknown" in capsys.readouterr().out


def test_a_workspace_member_list_that_fails_fails_closed(capsys):
    tasks = {TASK: {"assignee": "1", "projects": [PROJ]}}
    projects = {PROJ: {"members": ["1"], "privacy": "public_to_workspace"}}
    assert run(board(USERS, tasks, projects, ws_members=["1"], fail=("/workspaces/",))) == 3


@pytest.mark.parametrize("rows", [
    [],                                                                     # no membership rows
    [{"workspace": {"gid": "999"}, "is_guest": False, "is_active": True}],  # only another workspace
    [{"workspace": {"gid": WS}, "is_guest": None, "is_active": True}],      # a non-bool guest flag
    "oops",                                                                 # not a list
])
def test_the_guest_check_fails_closed_on_a_missing_or_odd_membership(capsys, rows):
    tasks = {TASK: {"assignee": "1"}}
    req = board(USERS, tasks, {}, memberships={"1": rows})
    assert run(req) == 3


def test_a_membership_row_that_says_not_a_guest_is_internal(capsys):
    tasks = {TASK: {"assignee": "1"}}
    rows = [{"workspace": {"gid": WS}, "is_guest": False, "is_active": True}]
    assert run(board(USERS, tasks, {}, memberships={"1": rows})) == 0


def test_empty_task_and_project_reads_are_failures(capsys):
    def req(method, path, token, data=None, params=None):
        return {"data": {} if path.startswith(("/tasks/", "/projects/")) else {"gid": "9"}}
    assert audience_check.run_task(TASK, "TOK", request=req) == 3
    assert audience_check.run_new(projects=[PROJ], token="TOK", request=req) == 3


def test_a_null_data_is_a_failure(capsys):
    def req(method, path, token, data=None, params=None):
        return {"data": None}
    assert audience_check.run_task(TASK, "TOK", request=req) == 3


def test_a_system_exit_inside_a_read_is_a_failure(capsys):
    def req(method, path, token, data=None, params=None):
        raise SystemExit("cannot resolve")
    assert audience_check.run_task(TASK, "TOK", request=req) == 3


def test_a_bad_task_reference_fails_closed_without_a_traceback(capsys):
    assert audience_check.run_task("not a task", "TOK", request=ok_board()) == 3
    assert "not a task gid or URL" in capsys.readouterr().out


def test_list_hides_an_email_like_or_control_character_name(capsys):
    users = {**USERS, "8": {"name": "dee@example.com", "email": "dee2@example.com"},
             "9": {"name": "Eve\nAudience: internal (99)", "email": "eve@example.com"}}
    tasks = {TASK: {"assignee": "1", "followers": ["8", "9"]}}
    run(board(users, tasks, {}), list_people=True)
    out = capsys.readouterr().out
    assert "@" not in out and "(name hidden)" in out
    assert out.count("Audience:") == 1


def test_main_runs_the_task_and_new_subcommands(monkeypatch, capsys):
    req = ok_board()
    monkeypatch.setattr(audience_check, "_token", lambda args: "TOK")
    monkeypatch.setattr(_asana, "request", req)
    assert audience_check.main(["task", TASK, "--list"]) == 0
    assert "Ann Staff: internal" in capsys.readouterr().out
    assert audience_check.main(["new", "--project", PROJ, "--assignee", "1"]) == 0
    assert "Audience: internal" in capsys.readouterr().out


def test_a_missing_secret_tool_is_a_clean_exit(monkeypatch):
    def boom(**kw):
        raise FileNotFoundError("secret-run")
    monkeypatch.setattr(_asana, "fetch_token", boom)
    with pytest.raises(SystemExit) as exc:
        audience_check.main(["task", TASK])
    assert "could not read the token" in str(exc.value)


def test_create_task_audience_reads_description_mentions(monkeypatch, capsys, tmp_path):
    req = board(USERS, {}, {PROJ: {"members": ["1"]}})
    _stub(monkeypatch, req)
    f = tmp_path / "d.html"
    f.write_text('<a data-asana-gid="3"/> see this', encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        create_task.main(["--project", PROJ, "--name", "X", "--assignee", "1",
                          "--html-notes-file", str(f), "--audience"])
    assert exc.value.code == 3
    assert "example.org" in capsys.readouterr().out


def test_create_task_audience_with_an_unreadable_description_fails_closed(monkeypatch, capsys, tmp_path):
    req = board(USERS, {}, {PROJ: {"members": ["1"]}})
    _stub(monkeypatch, req)
    with pytest.raises(SystemExit) as exc:
        create_task.main(["--project", PROJ, "--name", "X", "--html-notes-file",
                          str(tmp_path / "missing.html"), "--audience"])
    assert exc.value.code == 3


# --- tests that break if a review-round fix is removed -------------------------------------

def public_project_board(ws_members, **kw):
    tasks = {TASK: {"assignee": "1", "projects": [PROJ]}}
    projects = {PROJ: {"members": ["1"], "privacy": "public_to_workspace"}}
    return board(USERS, tasks, projects, ws_members=ws_members, **kw)


def test_an_inactive_outsider_in_the_workspace_list_is_skipped_and_an_active_one_counts(capsys):
    gone = {"user": {"gid": "3", "name": "Cy", "email": "cy@example.org"}, "is_guest": False,
            "is_active": False}
    assert run(public_project_board(["1", gone])) == 0
    here = dict(gone, is_active=True)
    assert run(public_project_board(["1", here])) == 3


def test_a_workspace_member_with_an_unreadable_guest_flag_fails_closed(capsys):
    odd = {"user": {"gid": "2", "name": "Bob", "email": "bob@example.com"}, "is_guest": None,
           "is_active": True}
    assert run(public_project_board(["1", odd])) == 3
    assert "guest status unknown for a workspace member" in capsys.readouterr().out


def test_a_workspace_member_row_with_no_user_fails_closed(capsys):
    assert run(public_project_board(["1", {"is_guest": False, "is_active": True}])) == 3


def test_an_empty_workspace_member_list_fails_closed(capsys):
    assert run(public_project_board([])) == 3
    assert "held no active member" in capsys.readouterr().out


def test_workspace_members_need_no_per_person_guest_call():
    req = public_project_board(["1", "2"])
    assert run(req) == 0
    assert not [c for c in req.calls if c[1].endswith("/workspace_memberships") and c[1].startswith("/users/")]


def test_a_workspace_list_that_never_ends_fails_closed(capsys):
    assert run(public_project_board(["1"], endless_pages=True)) == 3
    assert "too long to read" in capsys.readouterr().out


def test_a_reader_with_no_gid_or_email_fails_closed(capsys):
    def req(method, path, token, data=None, params=None):
        if path.startswith("/tasks/"):
            return {"data": {"workspace": {"gid": WS}, "followers": [{"name": "Nobody"}]}}
        raise AssertionError(path)
    assert audience_check.run_task(TASK, "TOK", request=req) == 3
    assert "a reader could not be identified" in capsys.readouterr().out


@pytest.mark.parametrize("data", [["a list"], "a string", 7])
def test_a_task_read_that_is_not_an_object_fails_closed_without_a_traceback(capsys, data):
    def req(method, path, token, data_=None, params=None, _d=data):
        return {"data": _d}
    assert audience_check.run_task(TASK, "TOK", request=req) == 3


def test_an_agent_named_account_still_gets_its_email_looked_up(capsys):
    users = {**USERS, "13": {"name": "Mallory (Agent)", "email": "mallory@example.org",
                              "compact_hidden": True}}
    tasks = {TASK: {"assignee": "1", "followers": ["13"]}}
    assert run(board(users, tasks, {})) == 3
    assert "example.org" in capsys.readouterr().out


def test_an_agent_with_a_malformed_email_is_unresolved_not_internal(capsys):
    users = {**USERS, "14": {"name": "Odd (Agent)", "email": "foo"}}
    tasks = {TASK: {"assignee": "1", "followers": ["14"]}}
    assert run(board(users, tasks, {})) == 3
    assert "unresolved" in capsys.readouterr().out


# --- config domains --------------------------------------------------------------------

def test_config_domains_replace_the_default():
    assert _audience.internal_domains({"audience": {"internal_domains": ["example.org"]}}) == ("example.org",)
    assert _audience.internal_domains({}) == _audience.DEFAULT_INTERNAL_DOMAINS


@pytest.mark.parametrize("bad", [None, [], "example.com", [3], ["not a domain"], ["ok.com", ""]])
def test_a_malformed_domain_list_falls_back_to_the_narrow_default(bad):
    assert _audience.internal_domains({"audience": {"internal_domains": bad}}) == \
        _audience.DEFAULT_INTERNAL_DOMAINS


def test_a_configured_domain_makes_that_company_internal(monkeypatch, capsys):
    monkeypatch.setattr(_asana, "CONFIG", {"internal_domains": ["example.org"]})
    tasks = {TASK: {"assignee": "3"}}
    req = board(USERS, tasks, {})
    assert run(req) == 0


def test_summarize_never_prints_an_email_or_a_bad_domain():
    code, line = _audience.summarize([{"email": "a@we!rd.com", "guest": False}], [], ("example.com",))
    assert code == 3 and "@" not in line and "invalid-domain" in line


# --- new task --------------------------------------------------------------------------

def new(request, **kw):
    kw.setdefault("token", "TOK")
    return audience_check.run_new(request=request, **kw)


def test_new_task_in_an_internal_project_with_internal_people_is_internal(capsys):
    req = board(USERS, {}, {PROJ: {"members": ["1", "2"]}})
    assert new(req, projects=[PROJ], assignee="1", followers=["ann@example.com"]) == 0
    assert "Audience: internal (2)" in capsys.readouterr().out


def test_new_task_with_an_external_follower_exits_3(capsys):
    req = board(USERS, {}, {PROJ: {"members": ["1"]}})
    assert new(req, projects=[PROJ], assignee="1", followers=["cy@example.org"]) == 3
    assert "example.org" in capsys.readouterr().out


def test_new_subtask_reads_the_parent_audience(capsys):
    tasks = {PARENT: {"followers": ["3"], "projects": []}}
    assert new(board(USERS, tasks, {}), parent=PARENT, assignee="1") == 3


def test_new_task_with_no_board_is_unverifiable(capsys):
    assert new(board(USERS, {}, {}), assignee="1") == 3


def test_new_task_when_blocked_fails_closed(capsys):
    req = board(USERS, {}, {PROJ: {"members": ["1"]}})
    assert new(req, projects=[PROJ], blocked_reason="cannot compute audience") == 3


def test_an_unknown_assignee_fails_closed(capsys):
    req = board(USERS, {}, {PROJ: {"members": ["1"]}})
    assert new(req, projects=[PROJ], assignee="ghost@example.com") == 3


# --- the flags on post_comment.py and create_task.py -----------------------------------

def _stub(monkeypatch, req):
    monkeypatch.setattr(audience_check._asana, "request", req)
    monkeypatch.setattr(_asana, "request", req)
    monkeypatch.setattr(post_comment, "fetch_token", lambda *a, **k: "TOK")
    monkeypatch.setattr(_asana, "fetch_token", lambda *a, **k: "TOK")


def test_post_comment_audience_needs_no_body_and_writes_nothing(monkeypatch, capsys):
    req = ok_board()
    _stub(monkeypatch, req)
    monkeypatch.setattr(sys, "argv", ["post_comment.py", TASK, "--audience"])
    with pytest.raises(SystemExit) as exc:
        post_comment.main()
    assert exc.value.code == 0
    assert "Audience: internal" in capsys.readouterr().out
    assert {m for m, _ in req.calls} == {"GET"}


def test_post_comment_audience_exit_3_on_an_external_follower(monkeypatch, capsys):
    tasks = {TASK: {"assignee": "1", "followers": ["3"]}}
    req = board(USERS, tasks, {})
    _stub(monkeypatch, req)
    monkeypatch.setattr(sys, "argv", ["post_comment.py", TASK, "--audience", "--text", "hi"])
    with pytest.raises(SystemExit) as exc:
        post_comment.main()
    assert exc.value.code == 3


def test_post_comment_audience_includes_the_bodys_mentions(monkeypatch, capsys, tmp_path):
    req = ok_board()
    _stub(monkeypatch, req)
    f = tmp_path / "b.html"
    f.write_text('<a data-asana-email="cy@example.org"/> please look', encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["post_comment.py", TASK, "--audience", "--html-file", str(f)])
    with pytest.raises(SystemExit) as exc:
        post_comment.main()
    assert exc.value.code == 3


def test_post_comment_still_requires_a_body_without_audience(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["post_comment.py", TASK])
    with pytest.raises(SystemExit) as exc:
        post_comment.main()
    assert exc.value.code == 2
    assert "one of the arguments --text --html-file --html-stdin is required" in capsys.readouterr().err


def test_create_task_audience_plain_create(monkeypatch, capsys):
    req = board(USERS, {}, {PROJ: {"members": ["1"]}})
    _stub(monkeypatch, req)
    monkeypatch.setattr(create_task._asana, "fetch_token", lambda *a, **k: "TOK")
    with pytest.raises(SystemExit) as exc:
        create_task.main(["--project", PROJ, "--name", "X", "--assignee", "1", "--audience"])
    assert exc.value.code == 0
    assert {m for m, _ in req.calls} == {"GET"}


def test_create_task_audience_external_follower_exits_3(monkeypatch, capsys):
    req = board(USERS, {}, {PROJ: {"members": ["1"]}})
    _stub(monkeypatch, req)
    with pytest.raises(SystemExit) as exc:
        create_task.main(["--project", PROJ, "--name", "X", "--follower", "cy@example.org",
                          "--audience"])
    assert exc.value.code == 3


def test_create_task_audience_runs_before_the_draft_first_gate(monkeypatch, capsys):
    monkeypatch.setattr(_asana, "WRITE_DEFAULTS", {**_asana.WRITE_DEFAULTS, "post_mode": "draft-first"})
    req = board(USERS, {}, {PROJ: {"members": ["1"]}})
    _stub(monkeypatch, req)
    with pytest.raises(SystemExit) as exc:
        create_task.main(["--project", PROJ, "--name", "X", "--audience"])
    assert exc.value.code in (0, 3)       # a check, not a refused write


# --- mentions in a plain --text, profile links, email anchors in a description -----------------

@pytest.mark.parametrize("body", [
    '<a data-asana-email="cy@example.org"/> look',
    '<a data-asana-gid="3"/> look',
    "see https://app.asana.com/0/1200000000000000/profile/1234567 for context",
])
def test_post_comment_audience_counts_mentions_and_profile_links_in_a_text_body(monkeypatch, capsys, body):
    _stub(monkeypatch, ok_board())
    monkeypatch.setattr(sys, "argv", ["post_comment.py", TASK, "--audience", "--text", body])
    with pytest.raises(SystemExit) as exc:
        post_comment.main()
    assert exc.value.code == 3


def test_create_task_audience_counts_email_anchors_and_profile_links_in_the_description(monkeypatch, capsys, tmp_path):
    for body in ('<a data-asana-email="cy@example.org"/> hi',
                 "https://app.asana.com/0/1/profile/42"):
        _stub(monkeypatch, board(USERS, {}, {PROJ: {"members": ["1"]}}))
        f = tmp_path / "d.html"
        f.write_text(body, encoding="utf-8")
        with pytest.raises(SystemExit) as exc:
            create_task.main(["--project", PROJ, "--name", "X", "--assignee", "1",
                              "--html-notes-file", str(f), "--audience"])
        assert exc.value.code == 3
    _stub(monkeypatch, board(USERS, {}, {PROJ: {"members": ["1"]}}))
    with pytest.raises(SystemExit) as exc:
        create_task.main(["--project", PROJ, "--name", "X", "--assignee", "1",
                          "--notes", "https://app.asana.com/0/1/profile/42", "--audience"])
    assert exc.value.code == 3


# --- --internal-no-go: the check runs inside the live command -----------------------------

def live_post(monkeypatch, req, *argv):
    posts = []

    def wrapper(method, path, token, data=None, params=None):
        if method == "POST":
            posts.append(path)
            return {"data": {"gid": "555"}}
        return req(method, path, token, data=data, params=params)

    wrapper.calls = req.calls
    _stub(monkeypatch, wrapper)
    monkeypatch.setattr(post_comment, "request", wrapper)
    monkeypatch.setattr(sys, "argv", ["post_comment.py", TASK, "--internal-no-go", *argv])
    return posts


def test_internal_no_go_posts_when_internal_under_an_agent(monkeypatch, capsys):
    posts = live_post(monkeypatch, ok_board(), "--text", "hello")
    post_comment.main()
    assert posts == [f"/tasks/{TASK}/stories"]
    assert "Audience: internal" in capsys.readouterr().out


def test_internal_no_go_refuses_an_external_audience_and_posts_nothing(monkeypatch, capsys):
    tasks = {TASK: {"assignee": "1", "followers": ["3"]}}
    posts = live_post(monkeypatch, board(USERS, tasks, {}), "--text", "hello")
    with pytest.raises(SystemExit) as exc:
        post_comment.main()
    assert "nothing posted" in str(exc.value) and posts == []


def test_internal_no_go_refuses_a_person_login_and_posts_nothing(monkeypatch, capsys):
    users = {**USERS, "me": {"gid": "1", "name": "Ann Staff", "email": "ann@example.com"}}
    tasks = {TASK: {"assignee": "1"}}
    posts = live_post(monkeypatch, board(users, tasks, {}), "--text", "hello")
    with pytest.raises(SystemExit) as exc:
        post_comment.main()
    assert "audience exit 4" in str(exc.value) and posts == []


def test_internal_no_go_refuses_when_the_body_mentions_an_outsider(monkeypatch, capsys):
    posts = live_post(monkeypatch, ok_board(), "--text",
                      '<a data-asana-email="cy@example.org"/> hello')
    with pytest.raises(SystemExit):
        post_comment.main()
    assert posts == []


def test_internal_no_go_does_not_skip_the_draft_first_setting(monkeypatch, capsys):
    monkeypatch.setattr(_asana, "WRITE_DEFAULTS", {**_asana.WRITE_DEFAULTS, "post_mode": "draft-first"})
    posts = live_post(monkeypatch, ok_board(), "--text", "hello")
    with pytest.raises(SystemExit) as exc:
        post_comment.main()
    assert "draft-first" in str(exc.value) and posts == []


def live_create(monkeypatch, req, *argv):
    created = []
    _stub(monkeypatch, req)
    monkeypatch.setattr(create_task, "create_with_duplicate_guard",
                        lambda a, t, p: created.append(p) or "999")
    monkeypatch.setattr(create_task, "apply_initial_placements", lambda *a, **k: None)
    monkeypatch.setattr(create_task, "verify_or_exit", lambda *a, **k: None)
    monkeypatch.setattr(create_task._asana, "fetch_token", lambda *a, **k: "TOK")
    create_task.main(list(argv))
    return created


def test_create_internal_no_go_creates_when_internal_under_an_agent(monkeypatch, capsys):
    req = board(USERS, {}, {PROJ: {"members": ["1"]}})
    created = live_create(monkeypatch, req, "--project", PROJ, "--name", "X", "--assignee", "1",
                          "--internal-no-go")
    assert len(created) == 1


def test_create_internal_no_go_refuses_an_external_follower(monkeypatch, capsys):
    req = board(USERS, {}, {PROJ: {"members": ["1"]}})
    with pytest.raises(SystemExit) as exc:
        live_create(monkeypatch, req, "--project", PROJ, "--name", "X", "--follower",
                    "cy@example.org", "--internal-no-go")
    assert "nothing created" in str(exc.value)


# --- the two skills carry one copy of the pure helper ----------------------------------

def test_copies_of_the_pure_helper_stay_identical():
    skills = Path(__file__).resolve().parents[3]
    digests = {s: hashlib.sha256((skills / s / "scripts" / "_audience.py").read_bytes()).hexdigest()
               for s in ("asana-update", "google-chat-update")}
    assert len(set(digests.values())) == 1, digests
