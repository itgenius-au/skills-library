"""update_task.py --move-section: move a task between sections of a project it is already in."""
import json
import sys

import pytest

import update_task

TASK = "1234567890"


class FakeAsana:
    """Holds the task's memberships and the section's project. addProject on a held project moves it."""

    def __init__(self, memberships=(), section_project="11", lose_write=False, fail_reads=(), stuck=False):
        self.memberships = {m[0]: m[1] for m in memberships}
        self.section_project = section_project
        self.lose_write = lose_write  # the write fails and never lands
        self.stuck = stuck  # the write succeeds but the section does not change
        self.fail_reads = fail_reads  # 1 = the first task read fails, 2 = the second
        self.task_reads = 0
        self.posts = []
        self.puts = []

    def request(self, method, path, token, data=None, params=None):
        if method == "GET" and path.startswith("/sections/"):
            assert params["opt_fields"] == "name,project.gid"
            return {"data": {"name": f"Section {path.rsplit('/', 1)[1]}",
                             "project": {"gid": self.section_project}}}
        if method == "GET":
            assert path == f"/tasks/{TASK}"
            self.task_reads += 1
            if self.task_reads in self.fail_reads:
                raise RuntimeError("Asana request failed after 5 attempts")
            return {"data": {"memberships": [
                {"project": {"gid": p, "name": f"Board {p}"},
                 "section": {"gid": s, "name": f"Section {s}"} if s else None}
                for p, s in self.memberships.items()
            ]}}
        if method == "PUT":
            self.puts.append(data)
            return {"data": {"name": "An idea"}}
        assert method == "POST" and path == f"/tasks/{TASK}/addProject"
        self.posts.append(data)
        if self.lose_write:
            raise TimeoutError("the request was lost")
        if not self.stuck:
            self.memberships[data["data"]["project"]] = data["data"]["section"]
        return {"data": {}}


def run(monkeypatch, fake, *argv):
    monkeypatch.setattr(update_task, "request", fake.request)
    monkeypatch.setattr(update_task, "fetch_token", lambda **kwargs: "token")
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, *argv])
    update_task.main()


def no_io(*args, **kwargs):
    raise AssertionError("a dry run must not touch Asana or the secret store")


def test_dry_run_shows_the_move_and_touches_nothing(monkeypatch, capsys):
    monkeypatch.setattr(update_task, "request", no_io)
    monkeypatch.setattr(update_task, "fetch_token", no_io)
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, "--move-section", "11=22", "--dry-run"])
    update_task.main()
    out = json.loads(capsys.readouterr().out)
    assert out["move_section"] == {"project": "11", "section": "22"}


@pytest.mark.parametrize("value", ["11", "11=", "=22", "11=22=33", "x=22", "٣=٣"])
def test_a_bad_value_is_refused_before_any_io(monkeypatch, capsys, value):
    monkeypatch.setattr(update_task, "request", no_io)
    monkeypatch.setattr(update_task, "fetch_token", no_io)
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, "--move-section", value])
    with pytest.raises(SystemExit) as exc:
        update_task.main()
    assert exc.value.code == 2
    assert "bad --move-section" in capsys.readouterr().err


def test_combining_with_add_project_for_the_same_project_is_refused(monkeypatch, capsys):
    monkeypatch.setattr(update_task, "request", no_io)
    monkeypatch.setattr(update_task, "fetch_token", no_io)
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, "--move-section", "11=22", "--add-project", "11=33"])
    with pytest.raises(SystemExit) as exc:
        update_task.main()
    assert exc.value.code == 2
    assert "cannot be combined" in capsys.readouterr().err


def test_a_task_not_in_the_project_is_refused_and_nothing_is_written(monkeypatch, capsys):
    fake = FakeAsana(memberships=[("99", "1")])
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--move-section", "11=22")
    assert exc.value.code == 2
    assert "task is not in project 11: use --add-project" in capsys.readouterr().err
    assert fake.posts == [] and fake.puts == []


def test_a_section_of_another_project_is_refused_and_nothing_is_written(monkeypatch, capsys):
    fake = FakeAsana(memberships=[("11", "1")], section_project="77")
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--move-section", "11=22")
    assert exc.value.code == 2
    assert "section 22 is not in project 11" in capsys.readouterr().err
    assert fake.posts == []


def test_a_task_already_in_the_section_is_a_no_op(monkeypatch, capsys):
    fake = FakeAsana(memberships=[("11", "22")])
    run(monkeypatch, fake, "--move-section", "11=22")
    assert "ALREADY in section 22" in capsys.readouterr().out
    assert fake.posts == []


def test_the_move_sends_the_exact_body_reads_back_and_leaves_completion_alone(monkeypatch, capsys):
    fake = FakeAsana(memberships=[("11", "1")])
    run(monkeypatch, fake, "--move-section", "11=22")
    assert fake.posts == [{"data": {"project": "11", "section": "22"}}]
    assert fake.puts == []
    assert fake.memberships == {"11": "22"}
    assert fake.task_reads == 2  # one read before, one read-back
    out = capsys.readouterr().out
    assert "Moved to section Section 22" in out
    assert f"https://app.asana.com/0/0/{TASK}/f" in out


def test_a_read_back_that_still_shows_the_old_section_prints_failed(monkeypatch, capsys):
    fake = FakeAsana(memberships=[("11", "1")], stuck=True)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--move-section", "11=22")
    assert exc.value.code != 0 and "FAILED" in str(exc.value.code)
    assert "Moved to" not in capsys.readouterr().out


def test_a_lost_write_is_not_retried_and_the_read_back_decides(monkeypatch, capsys):
    fake = FakeAsana(memberships=[("11", "1")], lose_write=True)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--move-section", "11=22")
    assert "FAILED" in str(exc.value.code)
    assert len(fake.posts) == 1
    assert "reading the task to check" in capsys.readouterr().err


def test_a_read_back_that_raises_prints_uncertain(monkeypatch, capsys):
    fake = FakeAsana(memberships=[("11", "1")], fail_reads=(2,))
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--move-section", "11=22")
    assert exc.value.code != 0 and "UNCERTAIN" in str(exc.value.code)
    assert "Moved to" not in capsys.readouterr().out


def test_a_refusal_after_a_field_write_does_not_claim_nothing_was_written(monkeypatch, capsys):
    fake = FakeAsana(memberships=[("99", "1")])
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--due", "2026-12-01", "--move-section", "11=22")
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert len(fake.puts) == 1 and fake.posts == []
    assert "section not moved" in err and "nothing written" not in err


def test_an_unreadable_task_after_a_field_write_says_section_not_moved(monkeypatch, capsys):
    fake = FakeAsana(memberships=[("11", "21")], fail_reads=(1,))
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--due", "2026-12-01", "--move-section", "11=22")
    assert "section not moved" in str(exc.value.code)
    assert fake.posts == []
