"""update_task.py --add-tag: add a tag to a task, with a read before and after."""
import json
import sys

import pytest

import update_task

TASK = "1234567890"
T1 = "1111111111"
T2 = "2222222222"
T3 = "3333333333"


class FakeAsana:
    """Holds the task's tags. addTag adds one unless the write is lost."""

    def __init__(self, tags=(), lose_write=False, lose_response=False, fail_reads=()):
        self.tags = list(tags)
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
            return {"data": {"tags": [{"gid": g, "name": f"Tag {g}"} for g in self.tags]}}
        assert method == "POST" and path == f"/tasks/{TASK}/addTag", (method, path)
        self.posts.append(data)
        if self.lose_write:
            raise TimeoutError("the request was lost")
        self.tags.append(data["data"]["tag"])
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


def test_adds_and_reads_back(monkeypatch, capsys):
    fake = FakeAsana(tags=(T2,))
    run(monkeypatch, fake, "--add-tag", T1)
    assert fake.posts == [{"data": {"tag": T1}}]
    assert f"Tagged: Tag {T1}" in capsys.readouterr().out


def test_positive_control_the_fake_really_adds_the_tag(monkeypatch, capsys):
    fake = FakeAsana()
    run(monkeypatch, fake, "--add-tag", T1)
    assert fake.tags == [T1]


def test_already_tagged_writes_nothing(monkeypatch, capsys):
    fake = FakeAsana(tags=(T1,))
    run(monkeypatch, fake, "--add-tag", T1)
    assert fake.posts == []
    assert f"Already tagged: Tag {T1}" in capsys.readouterr().out


def test_repeatable_adds_only_the_missing_one(monkeypatch, capsys):
    fake = FakeAsana(tags=(T1,))
    run(monkeypatch, fake, "--add-tag", T1, "--add-tag", T2)
    assert fake.posts == [{"data": {"tag": T2}}]
    out = capsys.readouterr().out
    assert f"Already tagged: Tag {T1}" in out
    assert f"Tagged: Tag {T2}" in out


def test_a_non_numeric_gid_is_refused_before_any_io(monkeypatch, capsys):
    monkeypatch.setattr(update_task, "request", no_io)
    monkeypatch.setattr(update_task, "fetch_token", no_io)
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, "--add-tag", "Titled"])
    with pytest.raises(SystemExit) as exc:
        update_task.main()
    assert exc.value.code == 2
    assert "--add-tag" in capsys.readouterr().err


def test_a_non_numeric_gid_is_refused_even_with_a_valid_one(monkeypatch, capsys):
    monkeypatch.setattr(update_task, "request", no_io)
    monkeypatch.setattr(update_task, "fetch_token", no_io)
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, "--add-tag", T1, "--add-tag", "12ab"])
    with pytest.raises(SystemExit) as exc:
        update_task.main()
    assert exc.value.code == 2


def test_tag_still_missing_after_the_write_prints_failed(monkeypatch, capsys):
    fake = FakeAsana(lose_write=True)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--add-tag", T1)
    assert "FAILED" in str(exc.value.code)
    assert "Tagged:" not in capsys.readouterr().out


def test_a_lost_response_that_landed_counts_as_success(monkeypatch, capsys):
    fake = FakeAsana(lose_response=True)
    run(monkeypatch, fake, "--add-tag", T1)
    captured = capsys.readouterr()
    assert "Tagged:" in captured.out
    assert "reading the task to check" in captured.err


def test_a_failed_read_back_prints_uncertain(monkeypatch, capsys):
    fake = FakeAsana(fail_reads=(2,))
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--add-tag", T1)
    assert "UNCERTAIN" in str(exc.value.code)
    assert "Tagged:" not in capsys.readouterr().out


def test_an_unreadable_task_writes_nothing(monkeypatch, capsys):
    fake = FakeAsana(fail_reads=(1,))
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--add-tag", T1)
    assert "nothing tagged" in str(exc.value.code)
    assert fake.posts == []


def test_dry_run_prints_the_plan_and_touches_nothing(monkeypatch, capsys):
    monkeypatch.setattr(update_task, "request", no_io)
    monkeypatch.setattr(update_task, "fetch_token", no_io)
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, "--add-tag", T1, "--dry-run"])
    update_task.main()
    out = json.loads(capsys.readouterr().out)
    assert out["add_tag"] == [T1]
