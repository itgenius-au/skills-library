"""update_task.py --clear-due: set due_on and due_at to null, reading the task before
(print the old date, skip the write when none) and after (confirm it is empty)."""
import json
import sys

import pytest

import update_task

TASK = "1234567890"


class FakeAsana:
    """A task with a due date. A PUT with null empties it, unless ignore_clear is set
    (the positive control: a write Asana silently ignores)."""

    def __init__(self, due_on=None, due_at=None, start_on=None, ignore_clear=False, fail_second_read=False):
        self.task = {"due_on": due_on, "due_at": due_at, "start_on": start_on, "start_at": None}
        self.ignore_clear = ignore_clear
        self.fail_second_read = fail_second_read
        self.reads = 0
        self.puts = []

    def request(self, method, path, token, data=None, params=None):
        assert path == f"/tasks/{TASK}"
        if method == "GET":
            self.reads += 1
            if self.fail_second_read and self.reads == 2:
                raise RuntimeError("Asana request failed after 5 attempts")
            assert "due_on" in params["opt_fields"] and "due_at" in params["opt_fields"]
            return {"data": dict(self.task)}
        assert method == "PUT"
        self.puts.append(data)
        if not self.ignore_clear:
            for key, value in data["data"].items():
                if key in self.task and value is None:
                    self.task[key] = None
            if not self.task["due_on"] and not self.task["due_at"]:
                # Live Asana (2026-11-20): clearing the due date also removes the start date.
                self.task["start_on"] = self.task["start_at"] = None
        return {"data": {"name": "A task"}}


def run(monkeypatch, fake, *argv):
    monkeypatch.setattr(update_task, "request", fake.request)
    monkeypatch.setattr(update_task, "fetch_token", lambda **kwargs: "token")
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, *argv])
    update_task.main()


def test_dry_run_sends_both_nulls_and_touches_nothing(monkeypatch, capsys):
    def no_io(*a, **k):
        raise AssertionError("a dry run must not touch Asana or the secret store")
    monkeypatch.setattr(update_task, "request", no_io)
    monkeypatch.setattr(update_task, "fetch_token", no_io)
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, "--clear-due", "--dry-run"])
    update_task.main()
    assert json.loads(capsys.readouterr().out) == {"data": {"due_on": None, "due_at": None}}


def test_clear_writes_both_nulls_prints_old_and_confirms(monkeypatch, capsys):
    fake = FakeAsana(due_on="2026-11-25", due_at="2026-11-25T03:00:00.000Z")
    run(monkeypatch, fake, "--clear-due")
    out = capsys.readouterr().out
    assert fake.puts == [{"data": {"due_on": None, "due_at": None}}]
    assert "Clearing due date; old due_on: 2026-11-25, old due_at: 2026-11-25T03:00:00.000Z" in out
    assert "Cleared: no due date now" in out
    assert fake.reads == 2


def test_no_due_date_skips_the_write(monkeypatch, capsys):
    fake = FakeAsana()
    run(monkeypatch, fake, "--clear-due")
    assert "No due date; nothing to do" in capsys.readouterr().out
    assert fake.puts == []
    assert fake.reads == 1


def test_already_empty_still_writes_the_other_fields(monkeypatch, capsys):
    fake = FakeAsana()
    run(monkeypatch, fake, "--clear-due", "--complete")
    assert fake.puts == [{"data": {"completed": True}}]


def test_due_and_clear_due_are_mutually_exclusive(monkeypatch, capsys):
    fake = FakeAsana(due_on="2026-11-25")
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--clear-due", "--due", "2026-12-01")
    assert exc.value.code == 2
    assert fake.puts == [] and fake.reads == 0


def test_still_set_after_write_fails(monkeypatch, capsys):
    fake = FakeAsana(due_on="2026-11-25", ignore_clear=True)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--clear-due")
    assert str(exc.value).startswith("FAILED")


def test_failed_readback_is_uncertain(monkeypatch, capsys):
    fake = FakeAsana(due_on="2026-11-25", fail_second_read=True)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--clear-due")
    assert str(exc.value).startswith("UNCERTAIN")


def test_failed_first_read_writes_nothing(monkeypatch, capsys):
    def boom(*a, **k):
        raise RuntimeError("down")
    monkeypatch.setattr(update_task, "request", boom)
    monkeypatch.setattr(update_task, "fetch_token", lambda **kwargs: "token")
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, "--clear-due"])
    with pytest.raises(SystemExit) as exc:
        update_task.main()
    assert str(exc.value).startswith("nothing written")


def test_start_date_is_reported_when_asana_removes_it(monkeypatch, capsys):
    fake = FakeAsana(due_on="2026-11-27", start_on="2026-11-20")
    run(monkeypatch, fake, "--clear-due")
    out = capsys.readouterr().out
    assert fake.puts == [{"data": {"due_on": None, "due_at": None}}]
    assert "Asana also removes the start date; old start: 2026-11-20" in out
    assert "Cleared: no due date now" in out
    assert "Start date still set" not in out


def test_no_start_date_prints_no_start_line(monkeypatch, capsys):
    fake = FakeAsana(due_on="2026-11-27")
    run(monkeypatch, fake, "--clear-due")
    assert "start date" not in capsys.readouterr().out
