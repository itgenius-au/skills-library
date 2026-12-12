"""update_task.py --add-follower: resolve, add, read back, and report a miss."""
import json
import sys

import pytest

import update_task

TASK = "1234567890"
USER = "1111111111"
USER2 = "2222222222"
OLD = "3333333333"
NAMES = {USER: "Ann Example", USER2: "Bo Example", OLD: "Old Follower"}
workspaces = []
EMAILS = {"ann@example.com": USER, "bo@example.com": USER2}


class FakeAsana:
    def __init__(self, followers=(), ignore_add=False, fail_read=False):
        self.followers = list(followers)
        self.ignore_add = ignore_add
        self.fail_read = fail_read
        self.calls = []

    def writes(self):
        return [c for c in self.calls if c[0] in ("POST", "PUT")]

    def __call__(self, method, path, token, **kwargs):
        self.calls.append((method, path, kwargs))
        if method == "POST" and path.endswith("/addFollowers"):
            if not self.ignore_add:
                for g in kwargs["data"]["data"]["followers"]:
                    if g not in self.followers:
                        self.followers.append(g)
            return {"data": {}}
        if method == "POST" and path.endswith("/removeFollowers"):
            gone = kwargs["data"]["data"]["followers"]
            self.followers = [f for f in self.followers if f not in gone]
            return {"data": {}}
        if method == "GET" and kwargs.get("params", {}).get("opt_fields") == "workspace.gid":
            assert path == f"/tasks/{TASK}"
            return {"data": {"workspace": {"gid": "202"}}}
        if method == "GET":
            assert path == f"/tasks/{TASK}"
            assert kwargs["params"]["opt_fields"].startswith("followers.gid")
            assert any(c[0] == "POST" for c in self.calls), "read-back before any write"
            if self.fail_read:
                raise OSError("read failed")
            return {"data": {"followers": [{"gid": f, "name": NAMES.get(f, f)} for f in self.followers]}}
        return {"data": {"name": "Task"}}


tokens_used = []


def run(monkeypatch, fake, *argv, token=None):
    tokens_used.clear()
    lookups = []
    workspaces.clear()

    def resolve(value, token, workspace=None):
        lookups.append(value)
        workspaces.append(workspace)
        if value not in EMAILS:
            raise SystemExit(f"cannot resolve user email to a gid: {value!r}")
        return EMAILS[value]

    monkeypatch.setattr(update_task, "request", fake)
    def fetch(**kwargs):
        tokens_used.append(kwargs)
        return "token"

    monkeypatch.setattr(update_task, "fetch_token", token or fetch)
    monkeypatch.setattr(update_task, "resolve_user_gid", resolve)
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, *argv])
    update_task.main()
    return lookups


def add_calls(fake):
    return [c for c in fake.calls if c[1].endswith("/addFollowers")]


def test_adds_one_follower_by_gid(monkeypatch, capsys):
    fake = FakeAsana()
    lookups = run(monkeypatch, fake, "--add-follower", USER)
    assert add_calls(fake) == [("POST", f"/tasks/{TASK}/addFollowers", {"data": {"data": {"followers": [USER]}}})]
    assert lookups == []
    assert "Following: Ann Example" in capsys.readouterr().out


def test_adds_one_follower_by_email_resolved(monkeypatch, capsys):
    fake = FakeAsana()
    lookups = run(monkeypatch, fake, "--add-follower", "ann@example.com")
    assert lookups == ["ann@example.com"]
    assert add_calls(fake)[0][2] == {"data": {"data": {"followers": [USER]}}}
    assert "Following: Ann Example" in capsys.readouterr().out


def test_repeatable_in_one_call(monkeypatch, capsys):
    fake = FakeAsana()
    run(monkeypatch, fake, "--add-follower", "ann@example.com", "--add-follower", USER2,
        "--add-follower", USER)
    calls = add_calls(fake)
    assert len(calls) == 1
    assert calls[0][2]["data"]["data"]["followers"] == [USER, USER2]
    assert "Following: Ann Example, Bo Example" in capsys.readouterr().out


def test_dry_run_writes_nothing(monkeypatch, capsys):
    fake = FakeAsana()
    run(monkeypatch, fake, "--add-follower", "ann@example.com", "--add-follower", USER2, "--dry-run")
    assert fake.calls == []
    assert json.loads(capsys.readouterr().out)["add_followers"] == [USER, USER2]


def test_bad_email_fails_before_any_write(monkeypatch):
    fake = FakeAsana()
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--assignee", "999", "--add-follower", USER,
            "--add-follower", "nobody@example.com")
    assert "nothing written" in str(exc.value)
    assert fake.calls == []


def test_non_email_non_gid_is_refused(monkeypatch):
    fake = FakeAsana()
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--add-follower", "someone")
    assert exc.value.code == 2
    assert fake.calls == []


def test_combined_with_remove_follower(monkeypatch, capsys):
    fake = FakeAsana(followers=[OLD])
    run(monkeypatch, fake, "--add-follower", USER, "--remove-follower", OLD)
    assert [c[1].rsplit("/", 1)[-1] for c in fake.writes()] == ["addFollowers", "removeFollowers"]
    assert fake.followers == [USER]
    out = capsys.readouterr().out
    assert "Following: Ann Example" in out and "Removed followers" in out


def test_same_user_in_add_and_remove_is_refused(monkeypatch):
    fake = FakeAsana()
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--add-follower", USER, "--remove-follower", USER)
    assert exc.value.code == 2
    assert fake.calls == []


def test_follower_still_missing_fails(monkeypatch):
    fake = FakeAsana(ignore_add=True)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--add-follower", USER)
    assert "FAILED" in str(exc.value)


def test_read_back_failure_is_uncertain(monkeypatch):
    fake = FakeAsana(fail_read=True)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--add-follower", USER)
    assert "UNCERTAIN" in str(exc.value)


class LostResponse(FakeAsana):
    """The POST raises. It may still have landed: the read-back decides."""

    def __init__(self, landed, **kwargs):
        super().__init__(**kwargs)
        self.landed = landed

    def __call__(self, method, path, token, **kwargs):
        if method == "POST" and path.endswith("/addFollowers"):
            self.calls.append((method, path, kwargs))
            if self.landed:
                self.followers.append(USER)
            raise TimeoutError("the response was lost")
        return super().__call__(method, path, token, **kwargs)


def test_lost_response_that_landed_succeeds(monkeypatch, capsys):
    run(monkeypatch, LostResponse(landed=True), "--add-follower", USER)
    captured = capsys.readouterr()
    assert "Following: Ann Example" in captured.out
    assert "reading the task to check" in captured.err


def test_post_that_did_not_land_fails(monkeypatch):
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, LostResponse(landed=False), "--add-follower", USER)
    assert "FAILED" in str(exc.value)


def test_write_gate_runs_before_the_write(monkeypatch):
    fake = FakeAsana()
    monkeypatch.setattr(update_task._asana, "write_gate",
                        lambda args: sys.exit("draft-first: show the write, then pass --approved"))
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--add-follower", USER)
    assert "draft-first" in str(exc.value)
    assert fake.writes() == []


def test_alternate_credentials_resolve_emails_in_the_tasks_workspace(monkeypatch):
    fake = FakeAsana()
    run(monkeypatch, fake, "--token-secret", "other-pat", "--token-project", "proj",
        "--add-follower", "ann@example.com")
    assert workspaces == ["202"]
    assert add_calls(fake)[0][2] == {"data": {"data": {"followers": [USER]}}}


def test_default_credentials_do_not_read_the_workspace(monkeypatch):
    fake = FakeAsana()
    run(monkeypatch, fake, "--add-follower", "ann@example.com")
    assert [c for c in fake.calls if c[0] == "GET" and c[2].get("params", {}).get("opt_fields") == "workspace.gid"] == []


def test_workspace_read_failure_refuses_live_with_nothing_written(monkeypatch):
    class NoWorkspace(FakeAsana):
        def __call__(self, method, path, token, **kwargs):
            if method == "GET" and kwargs.get("params", {}).get("opt_fields") == "workspace.gid":
                raise OSError("down")
            return super().__call__(method, path, token, **kwargs)

    fake = NoWorkspace()
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--token-secret", "other-pat", "--token-project", "proj",
            "--add-follower", "ann@example.com")
    assert "nothing written" in str(exc.value)
    assert fake.writes() == []


def test_email_resolving_to_a_removed_gid_is_refused_before_any_write(monkeypatch):
    fake = FakeAsana()
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--add-follower", "ann@example.com", "--remove-follower", USER)
    assert exc.value.code == 2
    assert fake.calls == []


def test_dry_run_marks_an_unresolvable_email(monkeypatch, capsys):
    fake = FakeAsana()
    run(monkeypatch, fake, "--add-follower", "nobody@example.com", "--dry-run")
    assert fake.calls == []
    planned = json.loads(capsys.readouterr().out)["add_followers"]
    assert planned == ["nobody@example.com (UNRESOLVED: a live run refuses)"]


def test_dry_run_with_no_readable_token_says_resolved_at_send(monkeypatch, capsys):
    def no_token(**kwargs):
        raise SystemExit("no token")

    fake = FakeAsana()
    run(monkeypatch, fake, "--add-follower", "ann@example.com", "--dry-run", token=no_token)
    assert fake.calls == []
    assert json.loads(capsys.readouterr().out)["add_followers"] == ["ann@example.com (resolved at send)"]


def test_only_the_named_people_are_sent_never_the_agent_or_owner(monkeypatch):
    monkeypatch.setattr(update_task._asana, "MY_USER_GID", "9990001", raising=False)
    monkeypatch.setattr(update_task._asana, "AGENT_USER_GIDS", ["9990002"], raising=False)
    fake = FakeAsana()
    run(monkeypatch, fake, "--add-follower", USER2)
    assert add_calls(fake)[0][2]["data"]["data"]["followers"] == [USER2]
    assert fake.followers == [USER2]


def test_alternate_credentials_are_used_for_the_lookup(monkeypatch):
    run(monkeypatch, FakeAsana(), "--token-secret", "other-pat", "--token-project", "proj",
        "--add-follower", "ann@example.com")
    assert tokens_used and all(k.get("secret_name") == "other-pat" for k in tokens_used)


def test_workspace_read_failure_in_dry_run_says_resolved_at_send(monkeypatch, capsys):
    class NoWorkspace(FakeAsana):
        def __call__(self, method, path, token, **kwargs):
            self.calls.append((method, path, kwargs))
            raise OSError("down")

    fake = NoWorkspace()
    run(monkeypatch, fake, "--token-secret", "other-pat", "--token-project", "proj",
        "--add-follower", "ann@example.com", "--dry-run")
    assert all(c[0] == "GET" for c in fake.calls)
    assert json.loads(capsys.readouterr().out)["add_followers"] == ["ann@example.com (resolved at send)"]


def test_assignee_alternate_credentials_resolve_email_in_tasks_workspace(monkeypatch):
    fake = FakeAsana()
    run(monkeypatch, fake, "--token-secret", "other-pat", "--token-project", "proj",
        "--assignee", "ann@example.com")
    assert workspaces == ["202"]
    puts = [c for c in fake.writes() if c[0] == "PUT"]
    assert len(puts) == 1 and puts[0][2]["data"] == {"data": {"assignee": USER}}


def test_assignee_default_credentials_do_not_read_the_workspace(monkeypatch):
    fake = FakeAsana()
    run(monkeypatch, fake, "--assignee", "ann@example.com")
    assert [c for c in fake.calls if c[0] == "GET" and c[2].get("params", {}).get("opt_fields") == "workspace.gid"] == []
    puts = [c for c in fake.writes() if c[0] == "PUT"]
    assert len(puts) == 1 and puts[0][2]["data"] == {"data": {"assignee": USER}}


def test_assignee_workspace_read_failure_refuses_live_with_nothing_written(monkeypatch):
    class NoWorkspace(FakeAsana):
        def __call__(self, method, path, token, **kwargs):
            if method == "GET" and kwargs.get("params", {}).get("opt_fields") == "workspace.gid":
                raise OSError("down")
            return super().__call__(method, path, token, **kwargs)

    fake = NoWorkspace()
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--token-secret", "other-pat", "--token-project", "proj",
            "--assignee", "ann@example.com")
    assert "nothing written" in str(exc.value)
    assert fake.writes() == []


def test_assignee_workspace_read_failure_in_dry_run_says_resolved_at_send(monkeypatch, capsys):
    class NoWorkspace(FakeAsana):
        def __call__(self, method, path, token, **kwargs):
            self.calls.append((method, path, kwargs))
            raise OSError("down")

    fake = NoWorkspace()
    run(monkeypatch, fake, "--token-secret", "other-pat", "--token-project", "proj",
        "--assignee", "ann@example.com", "--dry-run")
    out = capsys.readouterr().out
    assert "Assignee: ann@example.com -> (resolved at send)" in out
    assert fake.writes() == []


def test_assignee_empty_default_workspace_resolves_from_task_live(monkeypatch):
    monkeypatch.setattr(update_task._asana, "WORKSPACE", "")
    fake = FakeAsana()
    run(monkeypatch, fake, "--assignee", "ann@example.com")
    assert workspaces == ["202"]
    puts = [c for c in fake.writes() if c[0] == "PUT"]
    assert len(puts) == 1 and puts[0][2]["data"] == {"data": {"assignee": USER}}


def test_assignee_and_follower_emails_read_task_workspace_once(monkeypatch):
    fake = FakeAsana()
    run(monkeypatch, fake, "--token-secret", "other-pat", "--token-project", "proj",
        "--assignee", "ann@example.com", "--add-follower", "bo@example.com")
    assert workspaces == ["202", "202"]
    ws_reads = [c for c in fake.calls if c[0] == "GET" and c[2].get("params", {}).get("opt_fields") == "workspace.gid"]
    assert len(ws_reads) == 1
    assert add_calls(fake)[0][2] == {"data": {"data": {"followers": [USER2]}}}


def test_assignee_empty_default_workspace_dry_run_skips_malformed_lookup(monkeypatch, capsys):
    monkeypatch.setattr(update_task._asana, "WORKSPACE", "")
    fake = FakeAsana()
    lookups = run(monkeypatch, fake, "--assignee", "ann@example.com", "--dry-run")
    assert lookups == []
    assert fake.calls == []
    assert "Assignee: ann@example.com -> (resolved at send)" in capsys.readouterr().out


def test_assignee_null_workspace_on_task_surfaces_clean_error(monkeypatch):
    class NullWs(FakeAsana):
        def __call__(self, method, path, token, **kwargs):
            if method == "GET" and kwargs.get("params", {}).get("opt_fields") == "workspace.gid":
                return {"data": {"workspace": None}}
            return super().__call__(method, path, token, **kwargs)

    fake = NullWs()
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--token-secret", "other-pat", "--token-project", "proj",
            "--assignee", "ann@example.com")
    assert "the task names no workspace" in str(exc.value)
    assert "pass a user gid" in str(exc.value)
    assert fake.writes() == []


def test_assignee_and_follower_dry_run_ws_failure_marks_both_resolved_at_send(monkeypatch, capsys):
    class NoWorkspace(FakeAsana):
        def __call__(self, method, path, token, **kwargs):
            self.calls.append((method, path, kwargs))
            raise OSError("down")

    fake = NoWorkspace()
    run(monkeypatch, fake, "--token-secret", "other-pat", "--token-project", "proj",
        "--assignee", "ann@example.com", "--add-follower", "bo@example.com", "--dry-run")
    out = capsys.readouterr().out
    assert "Assignee: ann@example.com -> (resolved at send)" in out
    assert '"bo@example.com (resolved at send)"' in out
    assert len(fake.calls) == 1
