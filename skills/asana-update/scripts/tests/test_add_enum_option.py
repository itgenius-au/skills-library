"""add_enum_option.py: reads the field first, never duplicates, reads it back after the write."""
import json
import sys

import pytest

import add_enum_option

FIELD = "5550001"


class FakeAsana:
    def __init__(self, options, subtype="enum", drop_write=False, raise_on_write=False):
        self.options = [dict(o) for o in options]
        self.subtype = subtype
        self.drop_write = drop_write          # positive control: a write Asana silently ignores
        self.raise_on_write = raise_on_write  # a lost response that still landed
        self.posts = []

    def request(self, method, path, token, data=None, params=None):
        if method == "GET":
            assert path == f"/custom_fields/{FIELD}"
            return {"data": {"name": "App Type", "resource_subtype": self.subtype,
                             "enum_options": [dict(o) for o in self.options]}}
        assert method == "POST" and path == f"/custom_fields/{FIELD}/enum_options"
        self.posts.append(data)
        if not self.drop_write:
            new = {"gid": "999", "name": data["data"]["name"], "enabled": True}
            after = data["data"].get("insert_after")
            idx = next((i + 1 for i, o in enumerate(self.options) if o["gid"] == after), len(self.options))
            self.options.insert(idx, new)
        if self.raise_on_write:
            raise RuntimeError("Asana request failed after 5 attempts")
        return {"data": {"gid": "999"}}


def run(monkeypatch, fake, *argv):
    monkeypatch.setattr(add_enum_option, "request", fake.request)
    monkeypatch.setattr(add_enum_option, "fetch_token", lambda **kwargs: "token")
    monkeypatch.setattr(sys, "argv", ["add_enum_option.py", FIELD, *argv])
    add_enum_option.main()


OPTS = [{"gid": "1", "name": "Personal Agent", "enabled": True},
        {"gid": "2", "name": "Department Agent", "enabled": True}]


def test_adds_after_named_option_and_confirms(monkeypatch, capsys):
    fake = FakeAsana(OPTS)
    run(monkeypatch, fake, "--name", "Job Agent", "--after", "Department Agent")
    assert fake.posts == [{"data": {"name": "Job Agent", "enabled": True, "insert_after": "2"}}]
    assert [o["name"] for o in fake.options] == ["Personal Agent", "Department Agent", "Job Agent"]
    assert "OPTION_GID=999" in capsys.readouterr().out


def test_existing_name_adds_nothing(monkeypatch, capsys):
    fake = FakeAsana(OPTS)
    run(monkeypatch, fake, "--name", "Department Agent")
    assert fake.posts == []
    assert "already present, enabled: OPTION_GID=2" in capsys.readouterr().out


def test_disabled_existing_name_exits_1_without_adding(monkeypatch):
    fake = FakeAsana(OPTS + [{"gid": "3", "name": "Job Agent", "enabled": False}])
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, fake, "--name", "Job Agent")
    assert e.value.code == 1 and fake.posts == []


def test_silently_dropped_write_fails(monkeypatch, capsys):
    fake = FakeAsana(OPTS, drop_write=True)
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, fake, "--name", "Job Agent")
    assert e.value.code == 1
    assert "FAILED" in capsys.readouterr().err


def test_lost_response_that_landed_passes_on_read_back(monkeypatch, capsys):
    fake = FakeAsana(OPTS, raise_on_write=True)
    run(monkeypatch, fake, "--name", "Job Agent")
    assert "OPTION_GID=999" in capsys.readouterr().out


def test_unknown_after_refuses_before_any_write(monkeypatch):
    fake = FakeAsana(OPTS)
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, fake, "--name", "Job Agent", "--after", "Nope")
    assert e.value.code == 2 and fake.posts == []


def test_non_enum_field_refuses(monkeypatch, capsys):
    fake = FakeAsana(OPTS, subtype="text")
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, fake, "--name", "Job Agent")
    assert e.value.code == 2 and fake.posts == []
    assert "not an enum" in capsys.readouterr().err


def test_dry_run_touches_nothing(monkeypatch, capsys):
    def no_io(*a, **k):
        raise AssertionError("a dry run must not touch Asana or the secret store")
    monkeypatch.setattr(add_enum_option, "request", no_io)
    monkeypatch.setattr(add_enum_option, "fetch_token", no_io)
    monkeypatch.setattr(sys, "argv", ["add_enum_option.py", FIELD, "--name", "Job Agent", "--dry-run"])
    add_enum_option.main()
    assert json.loads(capsys.readouterr().out) == {"data": {"name": "Job Agent", "enabled": True}}


def test_bad_field_gid_is_a_usage_error(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["add_enum_option.py", "abc", "--name", "x"])
    with pytest.raises(SystemExit) as e:
        add_enum_option.main()
    assert e.value.code == 2
    assert "error: bad field" in capsys.readouterr().err
