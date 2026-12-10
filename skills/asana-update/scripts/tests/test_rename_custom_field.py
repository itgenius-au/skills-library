"""rename_custom_field.py: reads the field first, renames it by gid, reads it back after the write."""
import sys

import pytest

import rename_custom_field

FIELD = "5550001"


class FakeAsana:
    def __init__(self, name, created_by=True, drop_write=False, raise_on_write=False):
        self.name = name
        self.created_by = {"gid": "42"} if created_by else None
        self.drop_write = drop_write          # positive control: a write Asana silently ignores
        self.raise_on_write = raise_on_write  # a lost response that still landed
        self.puts = []

    def request(self, method, path, token, data=None, params=None):
        assert path == f"/custom_fields/{FIELD}"
        if method == "GET":
            return {"data": {"name": self.name, "resource_subtype": "enum",
                             "created_by": self.created_by, "is_global_to_workspace": True}}
        assert method == "PUT"
        assert set(data["data"]) == {"name"}, "the write sends the name only"
        self.puts.append(data)
        if not self.drop_write:
            self.name = data["data"]["name"]
        if self.raise_on_write:
            raise RuntimeError("Asana request failed after 5 attempts")
        return {"data": {"gid": FIELD}}


ARGS = ("--from", "Old Field", "--to", "New Field")


def run(monkeypatch, fake, *argv):
    monkeypatch.setattr(rename_custom_field, "request", fake.request)
    monkeypatch.setattr(rename_custom_field, "fetch_token", lambda **kwargs: "token")
    monkeypatch.setattr(sys, "argv", ["rename_custom_field.py", FIELD, *argv])
    rename_custom_field.main()


def exits(monkeypatch, fake, code, *argv):
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, fake, *argv)
    assert e.value.code == code


def test_renames_and_confirms(monkeypatch, capsys):
    fake = FakeAsana("Old Field")
    run(monkeypatch, fake, *ARGS)
    assert fake.puts == [{"data": {"name": "New Field"}}]
    assert fake.name == "New Field"
    assert f"FIELD_GID={FIELD}" in capsys.readouterr().out


def test_dry_run_reads_but_writes_nothing(monkeypatch, capsys):
    fake = FakeAsana("Old Field")
    run(monkeypatch, fake, *ARGS, "--dry-run")
    assert fake.puts == []
    out = capsys.readouterr().out
    assert f"PUT /custom_fields/{FIELD}" in out and '"name": "New Field"' in out


def test_already_renamed_is_a_no_op(monkeypatch, capsys):
    fake = FakeAsana("New Field")
    run(monkeypatch, fake, *ARGS)
    assert fake.puts == []
    assert "already renamed" in capsys.readouterr().out


def test_wrong_current_name_refuses(monkeypatch):
    fake = FakeAsana("Something Else")
    exits(monkeypatch, fake, 2, *ARGS)
    assert fake.puts == []


def test_asana_made_field_refuses(monkeypatch):
    fake = FakeAsana("Old Field", created_by=False)
    exits(monkeypatch, fake, 2, *ARGS)
    assert fake.puts == []


def test_dropped_write_fails(monkeypatch):
    fake = FakeAsana("Old Field", drop_write=True)
    exits(monkeypatch, fake, 1, *ARGS)


def test_lost_response_that_landed_passes(monkeypatch, capsys):
    fake = FakeAsana("Old Field", raise_on_write=True)
    run(monkeypatch, fake, *ARGS)
    assert fake.name == "New Field"
    assert f"FIELD_GID={FIELD}" in capsys.readouterr().out


def test_same_names_rejected(monkeypatch, capsys):
    fake = FakeAsana("Old Field")  # the field IS named --from, so only the equal-name guard can refuse
    exits(monkeypatch, fake, 2, "--from", "Old Field", "--to", "Old Field")
    assert "the same name" in capsys.readouterr().err
    assert fake.puts == []
