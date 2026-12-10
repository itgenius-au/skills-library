"""update_task.py --remove-follower: remove, read back, and report a miss."""
import json
import sys

import pytest

import update_task

TASK = "1234567890"
USER = "1111111111"


class FakeAsana:
    def __init__(self, followers=(), ignore_remove=False, fail_read=False):
        self.followers = list(followers)
        self.ignore_remove = ignore_remove
        self.fail_read = fail_read
        self.calls = []

    def __call__(self, method, path, token, **kwargs):
        self.calls.append((method, path, kwargs))
        if method == "POST" and path.endswith("/removeFollowers"):
            if not self.ignore_remove:
                gone = kwargs["data"]["data"]["followers"]
                self.followers = [f for f in self.followers if f not in gone]
            return {"data": {}}
        if method == "GET":
            if self.fail_read:
                raise OSError("read failed")
            return {"data": {"followers": [{"gid": f} for f in self.followers]}}
        return {"data": {"name": "Task"}}


def run(monkeypatch, fake, *argv):
    monkeypatch.setattr(update_task, "request", fake)
    monkeypatch.setattr(update_task, "fetch_token", lambda **kwargs: "token")
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, *argv])
    update_task.main()


def test_removes_follower_and_reads_back(monkeypatch, capsys):
    fake = FakeAsana(followers=[USER, "other"])
    run(monkeypatch, fake, "--remove-follower", USER)
    posts = [c for c in fake.calls if c[0] == "POST"]
    assert posts == [("POST", f"/tasks/{TASK}/removeFollowers", {"data": {"data": {"followers": [USER]}}})]
    assert fake.followers == ["other"]
    assert "Removed followers" in capsys.readouterr().out


def test_assignee_and_follower_in_one_run(monkeypatch):
    fake = FakeAsana(followers=[USER])
    run(monkeypatch, fake, "--assignee", "222", "--remove-follower", USER)
    assert [c[0] for c in fake.calls] == ["PUT", "POST", "GET"]


def test_follower_still_there_fails(monkeypatch):
    fake = FakeAsana(followers=[USER], ignore_remove=True)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--remove-follower", USER)
    assert "FAILED" in str(exc.value)


def test_read_back_failure_is_uncertain(monkeypatch):
    fake = FakeAsana(followers=[USER], fail_read=True)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--remove-follower", USER)
    assert "UNCERTAIN" in str(exc.value)


class LostResponse(FakeAsana):
    """The POST raises. It may still have landed: the read-back decides."""

    def __init__(self, landed, **kwargs):
        super().__init__(**kwargs)
        self.landed = landed

    def __call__(self, method, path, token, **kwargs):
        if method == "POST" and path.endswith("/removeFollowers"):
            self.calls.append((method, path, kwargs))
            if self.landed:
                self.followers = []
            raise TimeoutError("the response was lost")
        return super().__call__(method, path, token, **kwargs)


def test_lost_response_that_landed_succeeds(monkeypatch, capsys):
    run(monkeypatch, LostResponse(landed=True, followers=[USER]), "--remove-follower", USER)
    captured = capsys.readouterr()
    assert "Removed followers" in captured.out
    assert "reading the task to check" in captured.err


def test_post_that_did_not_land_fails(monkeypatch):
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, LostResponse(landed=False, followers=[USER]), "--remove-follower", USER)
    assert "FAILED" in str(exc.value)


def test_dry_run_writes_nothing(monkeypatch, capsys):
    fake = FakeAsana(followers=[USER])
    run(monkeypatch, fake, "--remove-follower", USER, "--dry-run")
    assert fake.calls == []
    assert json.loads(capsys.readouterr().out)["remove_followers"] == [USER]


def test_rejects_non_numeric_gid(monkeypatch):
    fake = FakeAsana()
    with pytest.raises(SystemExit):
        run(monkeypatch, fake, "--remove-follower", "someone@example.com")
    assert fake.calls == []
