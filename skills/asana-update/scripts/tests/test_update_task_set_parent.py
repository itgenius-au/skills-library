"""update_task.py --parent: make a task a subtask, with a read before and after."""
import json
import sys

import pytest

import update_task

TASK = "1234567890"
PARENT = "9876543210"
OTHER = "5555555555"


class FakeAsana:
    """Holds the task's parent. setParent sets it unless the write is lost."""

    def __init__(self, parent=None, task_ws="W1", parent_ws="W1", lose_response=False,
                 lose_write=False, fail_reads=(), fail_parent_read=False):
        self.parent = parent  # gid of the task's current parent, or None
        self.task_ws = task_ws
        self.parent_ws = parent_ws
        self.lose_response = lose_response  # the write lands, its response is lost
        self.lose_write = lose_write  # the write never lands, and the call fails
        self.fail_reads = fail_reads  # 1-based index among reads of the task itself
        self.fail_parent_read = fail_parent_read
        self.task_reads = 0
        self.memberships = []
        self.calls = []
        self.posts = []
        self.puts = []

    def request(self, method, path, token, data=None, params=None):
        assert token == "token"
        self.calls.append((method, path))
        if method == "GET":
            # Like Asana, return only the fields the request asks for, so a
            # dropped opt_fields entry fails a test instead of passing it.
            fields = (params or {}).get("opt_fields", "").split(",")
            if path == f"/tasks/{PARENT}":
                if self.fail_parent_read:
                    raise RuntimeError("HTTP 404")
                out = {}
                if "name" in fields:
                    out["name"] = "The parent"
                if "workspace.gid" in fields:
                    out["workspace"] = {"gid": self.parent_ws}
                return {"data": out}
            assert path == f"/tasks/{TASK}"
            self.task_reads += 1
            if self.task_reads in self.fail_reads:
                raise RuntimeError("Asana request failed after 5 attempts")
            out = {}
            if "parent.gid" in fields:
                out["parent"] = ({"gid": self.parent, "name": f"Parent {self.parent}"}
                                 if self.parent else None)
            if "workspace.gid" in fields:
                out["workspace"] = {"gid": self.task_ws}
            if "memberships.project.gid" in fields:
                out["memberships"] = self.memberships
            return {"data": out}
        if method == "PUT":
            self.puts.append(data)
            return {"data": {"name": "An idea"}}
        assert method == "POST", (method, path)
        if path == f"/tasks/{TASK}/setParent":
            self.posts.append((path, data))
            if self.lose_write:
                raise TimeoutError("the request was lost")
            self.parent = data["data"]["parent"]
            if self.lose_response:
                raise TimeoutError("the response was lost")
            return {"data": {}}
        assert path == f"/tasks/{TASK}/addProject"
        self.posts.append((path, data))
        body = data["data"]
        self.memberships.append({"project": {"gid": body["project"], "name": "Board"},
                                 "section": {"gid": body["section"], "name": "Sec"}})
        return {"data": {}}


def run(monkeypatch, fake, *argv):
    monkeypatch.setattr(update_task, "request", fake.request)
    monkeypatch.setattr(update_task, "fetch_token", lambda **kwargs: "token")
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, *argv])
    update_task.main()


def no_io(*args, **kwargs):
    raise AssertionError("this path must not touch Asana or the secret store")


def test_dry_run_shows_set_parent_and_touches_nothing(monkeypatch, capsys):
    monkeypatch.setattr(update_task, "request", no_io)
    monkeypatch.setattr(update_task, "fetch_token", no_io)
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, "--parent", PARENT, "--dry-run"])
    update_task.main()
    out = json.loads(capsys.readouterr().out)
    assert out["set_parent"] == {"parent": PARENT}


def test_dry_run_shows_both_keys_together(monkeypatch, capsys):
    monkeypatch.setattr(update_task, "request", no_io)
    monkeypatch.setattr(update_task, "fetch_token", no_io)
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, "--parent", PARENT,
                                      "--add-project", "11=22", "--dry-run"])
    update_task.main()
    out = json.loads(capsys.readouterr().out)
    assert out["set_parent"] == {"parent": PARENT}
    assert out["add_project"] == [{"project": "11", "section": "22"}]


def test_parent_equal_to_the_task_is_refused_before_any_io(monkeypatch, capsys):
    monkeypatch.setattr(update_task, "request", no_io)
    monkeypatch.setattr(update_task, "fetch_token", no_io)
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, "--parent", TASK])
    with pytest.raises(SystemExit) as exc:
        update_task.main()
    assert exc.value.code == 2
    assert "--parent" in capsys.readouterr().err


def test_a_bad_task_argument_is_named_as_the_task_not_parent(monkeypatch, capsys):
    monkeypatch.setattr(update_task, "request", no_io)
    monkeypatch.setattr(update_task, "fetch_token", no_io)
    monkeypatch.setattr(sys, "argv", ["update_task.py", "not-a-task", "--parent", PARENT])
    with pytest.raises(SystemExit) as exc:
        update_task.main()
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "bad task" in err
    assert "bad --parent" not in err


def test_an_asana_url_is_accepted_for_parent(monkeypatch, capsys):
    fake = FakeAsana()
    run(monkeypatch, fake, "--parent", f"https://app.asana.com/0/0/{PARENT}/f")
    assert fake.posts == [(f"/tasks/{TASK}/setParent", {"data": {"parent": PARENT}})]


def test_already_parented_sends_no_post(monkeypatch, capsys):
    fake = FakeAsana(parent=PARENT)
    run(monkeypatch, fake, "--parent", PARENT)
    assert fake.posts == []
    assert "Already a subtask of" in capsys.readouterr().out


def test_normal_path_posts_once_then_reads_back(monkeypatch, capsys):
    fake = FakeAsana()
    run(monkeypatch, fake, "--parent", PARENT)
    assert fake.posts == [(f"/tasks/{TASK}/setParent", {"data": {"parent": PARENT}})]
    out = capsys.readouterr().out
    assert "Parent before: none" in out
    assert "Parent set: [Parent " in out
    assert f"Task: https://app.asana.com/0/0/{TASK}/f" in out


def test_a_move_from_another_parent_names_the_old_one(monkeypatch, capsys):
    fake = FakeAsana(parent=OTHER)
    run(monkeypatch, fake, "--parent", PARENT)
    assert f"Parent before: [Parent {OTHER}]" in capsys.readouterr().out
    assert fake.parent == PARENT


def test_a_lost_response_that_landed_counts_as_success(monkeypatch, capsys):
    fake = FakeAsana(lose_response=True)
    run(monkeypatch, fake, "--parent", PARENT)
    captured = capsys.readouterr()
    assert "Parent set" in captured.out
    assert "reading the task to check" in captured.err


def test_another_parent_after_the_write_prints_failed(monkeypatch, capsys):
    fake = FakeAsana(parent=OTHER, lose_write=True)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--parent", PARENT)
    assert "FAILED" in str(exc.value.code)
    assert "Parent set" not in capsys.readouterr().out


def test_a_failed_read_back_prints_uncertain(monkeypatch, capsys):
    fake = FakeAsana(fail_reads=(2,))
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--parent", PARENT)
    assert "UNCERTAIN" in str(exc.value.code)
    assert "Parent set" not in capsys.readouterr().out


def test_a_workspace_mismatch_is_refused_without_a_post(monkeypatch, capsys):
    fake = FakeAsana(parent_ws="W2")
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--parent", PARENT)
    assert "REFUSING" in str(exc.value.code)
    assert fake.posts == []


def test_an_unreadable_parent_writes_nothing(monkeypatch, capsys):
    fake = FakeAsana(fail_parent_read=True)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--parent", PARENT)
    assert "nothing written" in str(exc.value.code)
    assert fake.posts == []


def test_an_unreadable_task_after_a_put_does_not_claim_nothing_was_written(monkeypatch, capsys):
    fake = FakeAsana(fail_reads=(1,))
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--due", "2026-12-01", "--parent", PARENT)
    assert "nothing written" not in str(exc.value.code)
    assert "parent not set" in str(exc.value.code)
    assert len(fake.puts) == 1
    assert fake.posts == []


def test_parent_and_add_project_both_run_parent_first(monkeypatch, capsys):
    fake = FakeAsana()
    run(monkeypatch, fake, "--parent", PARENT, "--add-project", "11=22")
    paths = [path for path, _ in fake.posts]
    assert paths == [f"/tasks/{TASK}/setParent", f"/tasks/{TASK}/addProject"]
