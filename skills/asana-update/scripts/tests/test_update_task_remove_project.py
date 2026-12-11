"""update_task.py --remove-project: take a task out of a project, with a read before and after."""
import json
import sys

import pytest

import update_task

TASK = "1234567890"
P1 = "1111111111"
P2 = "2222222222"
P3 = "3333333333"


class FakeAsana:
    """Holds the task's projects. removeProject drops one unless the write is lost."""

    def __init__(self, projects=(P1, P2), parent=None, lose_write=False,
                 lose_response=False, fail_reads=()):
        self.projects = list(projects)
        self.parent = parent
        self.lose_write = lose_write  # the write never lands, and the call fails
        self.lose_response = lose_response  # the write lands, its response is lost
        self.fail_reads = fail_reads  # 1-based index among reads of the task
        self.reads = 0
        self.posts = []

    def request(self, method, path, token, data=None, params=None):
        assert token == "token"
        assert path.startswith(f"/tasks/{TASK}")
        if method == "GET":
            self.reads += 1
            if self.reads in self.fail_reads:
                raise RuntimeError("Asana request failed after 5 attempts")
            fields = (params or {}).get("opt_fields", "").split(",")
            out = {}
            if "memberships.project.gid" in fields:
                out["memberships"] = [{"project": {"gid": g, "name": f"Board {g}"}}
                                      for g in self.projects]
            if "parent.gid" in fields:
                out["parent"] = {"gid": self.parent} if self.parent else None
            return {"data": out}
        assert method == "POST" and path == f"/tasks/{TASK}/removeProject", (method, path)
        self.posts.append(data)
        if self.lose_write:
            raise TimeoutError("the request was lost")
        self.projects.remove(data["data"]["project"])
        if self.lose_response:
            raise TimeoutError("the response was lost")
        return {"data": {}}


def run(monkeypatch, fake, *argv):
    monkeypatch.setattr(update_task, "request", fake.request)
    monkeypatch.setattr(update_task, "fetch_token", lambda **kwargs: "token")
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, *argv])
    update_task.main()


def no_io(*args, **kwargs):
    raise AssertionError("this path must not touch Asana or the secret store")


def test_removes_and_reads_back(monkeypatch, capsys):
    fake = FakeAsana()
    run(monkeypatch, fake, "--remove-project", P1)
    assert fake.posts == [{"data": {"project": P1}}]
    out = capsys.readouterr().out
    assert f"Removed from: Board {P1}" in out
    assert f"Still in: Board {P2}" in out


def test_positive_control_the_fake_really_drops_the_project(monkeypatch, capsys):
    fake = FakeAsana()
    run(monkeypatch, fake, "--remove-project", P1)
    assert fake.projects == [P2]


def test_not_in_project_is_a_no_op(monkeypatch, capsys):
    fake = FakeAsana()
    run(monkeypatch, fake, "--remove-project", P3)
    assert fake.posts == []
    assert f"Not in project {P3}; nothing to do" in capsys.readouterr().out


def test_repeatable_removes_two(monkeypatch, capsys):
    fake = FakeAsana(projects=(P1, P2, P3))
    run(monkeypatch, fake, "--remove-project", P1, "--remove-project", P2)
    assert fake.projects == [P3]
    assert len(fake.posts) == 2


def test_refuses_to_orphan_a_task_with_no_parent(monkeypatch, capsys):
    fake = FakeAsana(projects=(P1,))
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--remove-project", P1)
    assert exc.value.code == 2
    assert fake.posts == []
    assert "orphan" in capsys.readouterr().err


def test_refuses_when_all_projects_are_removed_together(monkeypatch, capsys):
    fake = FakeAsana(projects=(P1, P2))
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--remove-project", P1, "--remove-project", P2)
    assert exc.value.code == 2
    assert fake.posts == []


def test_last_project_is_allowed_when_the_task_has_a_parent(monkeypatch, capsys):
    fake = FakeAsana(projects=(P1,), parent="777")
    run(monkeypatch, fake, "--remove-project", P1)
    assert fake.projects == []
    assert "Still in: (no project)" in capsys.readouterr().out


def test_same_gid_in_add_and_remove_is_refused_before_any_io(monkeypatch, capsys):
    monkeypatch.setattr(update_task, "request", no_io)
    monkeypatch.setattr(update_task, "fetch_token", no_io)
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, "--add-project", P1,
                                      "--remove-project", P1])
    with pytest.raises(SystemExit) as exc:
        update_task.main()
    assert exc.value.code == 2
    assert "--add-project" in capsys.readouterr().err


def test_a_non_numeric_gid_is_refused(monkeypatch, capsys):
    monkeypatch.setattr(update_task, "request", no_io)
    monkeypatch.setattr(update_task, "fetch_token", no_io)
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, "--remove-project", "abc"])
    with pytest.raises(SystemExit) as exc:
        update_task.main()
    assert exc.value.code == 2


def test_still_in_project_after_the_write_prints_failed(monkeypatch, capsys):
    fake = FakeAsana(lose_write=True)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--remove-project", P1)
    assert "FAILED" in str(exc.value.code)
    assert "Removed from" not in capsys.readouterr().out


def test_a_lost_response_that_landed_counts_as_success(monkeypatch, capsys):
    fake = FakeAsana(lose_response=True)
    run(monkeypatch, fake, "--remove-project", P1)
    captured = capsys.readouterr()
    assert "Removed from" in captured.out
    assert "reading the task to check" in captured.err


def test_a_failed_read_back_prints_uncertain(monkeypatch, capsys):
    fake = FakeAsana(fail_reads=(2,))
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--remove-project", P1)
    assert "UNCERTAIN" in str(exc.value.code)
    assert "Removed from" not in capsys.readouterr().out


def test_an_unreadable_task_writes_nothing(monkeypatch, capsys):
    fake = FakeAsana(fail_reads=(1,))
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--remove-project", P1)
    assert "nothing removed" in str(exc.value.code)
    assert fake.posts == []


def test_dry_run_prints_the_plan_and_touches_nothing(monkeypatch, capsys):
    monkeypatch.setattr(update_task, "request", no_io)
    monkeypatch.setattr(update_task, "fetch_token", no_io)
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, "--remove-project", P1, "--dry-run"])
    update_task.main()
    out = json.loads(capsys.readouterr().out)
    assert out["remove_project"] == [P1]
