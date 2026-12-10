"""rename_enum_option.py: reads the field first, renames by gid, reads it back after the write."""
import sys

import pytest

import add_enum_option
import rename_enum_option

FIELD = "5550001"


class FakeAsana:
    def __init__(self, options, subtype="enum", drop_write=False, raise_on_write=False):
        self.options = [dict(o) for o in options]
        self.subtype = subtype
        self.drop_write = drop_write          # positive control: a write Asana silently ignores
        self.raise_on_write = raise_on_write  # a lost response that still landed
        self.puts = []

    def request(self, method, path, token, data=None, params=None):
        if method == "GET":
            assert path == f"/custom_fields/{FIELD}"
            return {"data": {"name": "App Type", "resource_subtype": self.subtype,
                             "enum_options": [dict(o) for o in self.options]}}
        assert method == "PUT" and path.startswith("/enum_options/")
        self.puts.append((path, data))
        gid = path.rsplit("/", 1)[1]
        if not self.drop_write:
            for o in self.options:
                if o["gid"] == gid:
                    o["name"] = data["data"]["name"]
        if self.raise_on_write:
            raise RuntimeError("Asana request failed after 5 attempts")
        return {"data": {"gid": gid}}


def run(monkeypatch, fake, *argv):
    # request is patched in both modules: read_field lives in add_enum_option
    monkeypatch.setattr(rename_enum_option, "request", fake.request)
    monkeypatch.setattr(add_enum_option, "request", fake.request)
    monkeypatch.setattr(rename_enum_option, "fetch_token", lambda **kwargs: "token")
    monkeypatch.setattr(sys, "argv", ["rename_enum_option.py", FIELD, *argv])
    rename_enum_option.main()


OPTS = [{"gid": "1", "name": "Personal Agent", "enabled": True},
        {"gid": "2", "name": "Old Name", "enabled": True}]
ARGS = ("--from", "Old Name", "--to", "New Name")


def exits(monkeypatch, fake, code, *argv):
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, fake, *argv)
    assert e.value.code == code


def test_renames_and_confirms(monkeypatch, capsys):
    fake = FakeAsana(OPTS)
    run(monkeypatch, fake, *ARGS)
    assert fake.puts == [("/enum_options/2", {"data": {"name": "New Name"}})]
    assert [o["name"] for o in fake.options] == ["Personal Agent", "New Name"]
    out = capsys.readouterr().out
    assert "options after" in out and "OPTION_GID=2" in out


def test_dry_run_reads_but_writes_nothing(monkeypatch, capsys):
    fake = FakeAsana(OPTS)
    run(monkeypatch, fake, *ARGS, "--dry-run")
    assert fake.puts == []
    out = capsys.readouterr().out
    assert "PUT /enum_options/2" in out and '"name": "New Name"' in out and "OPTION_GID=2" in out


def test_missing_from_refuses(monkeypatch):
    fake = FakeAsana(OPTS)
    exits(monkeypatch, fake, 2, "--from", "Nope", "--to", "New Name")
    assert fake.puts == []


def test_two_options_named_from_refuse(monkeypatch):
    fake = FakeAsana(OPTS + [{"gid": "3", "name": "Old Name", "enabled": True}])
    exits(monkeypatch, fake, 2, *ARGS)
    assert fake.puts == []


def test_disabled_from_refuses(monkeypatch, capsys):
    fake = FakeAsana([OPTS[0], {"gid": "2", "name": "Old Name", "enabled": False}])
    exits(monkeypatch, fake, 2, *ARGS)
    assert fake.puts == [] and "enable it in Asana first" in capsys.readouterr().err


def test_already_renamed_is_idempotent(monkeypatch, capsys):
    fake = FakeAsana([OPTS[0], {"gid": "2", "name": "New Name", "enabled": True}])
    run(monkeypatch, fake, *ARGS)
    assert fake.puts == []
    assert "already renamed: OPTION_GID=2" in capsys.readouterr().out


def test_both_names_exist_refuses(monkeypatch):
    fake = FakeAsana(OPTS + [{"gid": "3", "name": "New Name", "enabled": True}])
    exits(monkeypatch, fake, 2, *ARGS)
    assert fake.puts == []


def test_lost_response_that_landed_passes_on_read_back(monkeypatch, capsys):
    fake = FakeAsana(OPTS, raise_on_write=True)
    run(monkeypatch, fake, *ARGS)
    captured = capsys.readouterr()
    assert "OPTION_GID=2" in captured.out and "write raised RuntimeError" in captured.err


def test_silently_dropped_write_fails(monkeypatch, capsys):
    fake = FakeAsana(OPTS, drop_write=True)
    exits(monkeypatch, fake, 1, *ARGS)
    assert "FAILED" in capsys.readouterr().err


def test_non_enum_field_refuses(monkeypatch, capsys):
    fake = FakeAsana(OPTS, subtype="text")
    exits(monkeypatch, fake, 2, *ARGS)
    assert fake.puts == [] and "not an enum" in capsys.readouterr().err


def test_same_from_and_to_is_a_usage_error(monkeypatch, capsys):
    fake = FakeAsana(OPTS)
    exits(monkeypatch, fake, 2, "--from", "Old Name", "--to", " Old Name ")
    assert fake.puts == [] and "are the same name" in capsys.readouterr().err


def test_disabled_option_named_to_refuses(monkeypatch, capsys):
    # Review finding: a disabled option already named --to must block the rename, or two options share a name.
    fake = FakeAsana(OPTS + [{"gid": "3", "name": "New Name", "enabled": False}])
    exits(monkeypatch, fake, 2, *ARGS)
    assert fake.puts == []
    assert "one is disabled" in capsys.readouterr().err


def test_only_a_disabled_option_named_to_is_not_already_done(monkeypatch):
    fake = FakeAsana([{"gid": "1", "name": "Personal Agent", "enabled": True},
                      {"gid": "3", "name": "New Name", "enabled": False}])
    exits(monkeypatch, fake, 2, *ARGS)
    assert fake.puts == []


def test_multi_enum_field_is_renamed(monkeypatch):
    fake = FakeAsana(OPTS, subtype="multi_enum")
    run(monkeypatch, fake, *ARGS)
    assert fake.puts == [("/enum_options/2", {"data": {"name": "New Name"}})]


def test_bad_field_gid_is_a_usage_error(monkeypatch):
    fake = FakeAsana(OPTS)
    monkeypatch.setattr(rename_enum_option, "fetch_token", lambda **kwargs: "token")
    monkeypatch.setattr(sys, "argv", ["rename_enum_option.py", "12ab", *ARGS])
    with pytest.raises(SystemExit) as e:
        rename_enum_option.main()
    assert e.value.code == 2
    assert fake.puts == []
