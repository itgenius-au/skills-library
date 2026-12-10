"""create_custom_field.py: idempotent, reads before it writes, reads back after."""
import sys

import pytest

import create_custom_field

PROJECT = "7770001"
WS = "42"


class FakeAsana:
    def __init__(self, on_project=(), workspace=(), fail_attach=False, attach_lands_but_raises=False,
                 lose_create=False, lose_create_but_land=True, fail_read_after_write=False):
        self.on_project = [dict(f) for f in on_project]
        self.workspace = [dict(f) for f in workspace]
        self.fail_attach = fail_attach
        self.attach_lands_but_raises = attach_lands_but_raises
        self.lose_create = lose_create
        self.lose_create_but_land = lose_create_but_land
        self.fail_read_after_write = fail_read_after_write
        self.posts = []

    def page(self, rows, params):
        """Serve a list in two pages (when it has 2+ rows) so the pagination loop is covered."""
        if len(rows) < 2:
            return {"data": rows}
        if (params or {}).get("offset") == "1":
            return {"data": rows[1:]}
        return {"data": rows[:1], "next_page": {"offset": "1"}}

    def request(self, method, path, token, data=None, params=None):
        if method == "GET":
            if path == f"/projects/{PROJECT}":
                return {"data": {"name": "Proj", "workspace": {"gid": WS}}}
            if self.fail_read_after_write and self.posts and path != f"/workspaces/{WS}/custom_fields":
                raise RuntimeError("read failed")
            if path == f"/projects/{PROJECT}/custom_field_settings":
                return self.page([{"gid": "s" + f["gid"], "custom_field": dict(f)} for f in self.on_project],
                                 params)
            if path == f"/workspaces/{WS}/custom_fields":
                if self.fail_read_after_write and self.posts:
                    raise RuntimeError("read failed")
                return self.page([dict(f) for f in self.workspace], params)
            raise AssertionError(f"unexpected GET {path}")
        self.posts.append((path, data))
        if path == "/custom_fields":
            d = data["data"]
            new = {"gid": "900", "name": d["name"], "resource_subtype": d["resource_subtype"],
                   "precision": d.get("precision"),
                   "enum_options": [{"name": o["name"], "enabled": True} for o in d.get("enum_options", [])]}
            if not self.lose_create or self.lose_create_but_land:
                self.workspace.append(new)
            if self.lose_create:
                raise RuntimeError("Asana request failed after 5 attempts")
            return {"data": {"gid": "900"}}
        assert path == f"/projects/{PROJECT}/addCustomFieldSetting"
        if self.fail_attach:
            raise RuntimeError("boom")
        field = next(f for f in self.workspace if f["gid"] == data["data"]["custom_field"])
        self.on_project.append(field)
        if self.attach_lands_but_raises:
            raise RuntimeError("response lost")
        return {"data": {}}


def run(monkeypatch, fake, *argv):
    monkeypatch.setattr(create_custom_field, "request", fake.request)
    monkeypatch.setattr(create_custom_field, "fetch_token", lambda **kwargs: "token")
    monkeypatch.setattr(sys, "argv", ["create_custom_field.py", "--project", PROJECT, *argv])
    create_custom_field.main()


def exits(monkeypatch, fake, *argv):
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, fake, *argv)
    return e.value.code


def test_already_on_project_is_a_no_op(monkeypatch, capsys):
    fake = FakeAsana(on_project=[{"gid": "5", "name": "Risk", "resource_subtype": "text"}])
    run(monkeypatch, fake, "--name", "Risk", "--type", "text")
    assert fake.posts == []
    out = capsys.readouterr().out
    assert "ALREADY_ON_PROJECT field_gid=5 type=text" in out and "\nFIELD_GID=5\n" in out


def test_type_mismatch_on_project_exits_2(monkeypatch, capsys):
    fake = FakeAsana(on_project=[{"gid": "5", "name": "Risk", "resource_subtype": "text"}])
    assert exits(monkeypatch, fake, "--name", "Risk", "--type", "number") == 2
    assert fake.posts == []
    assert "type is 'text'" in capsys.readouterr().err


def test_already_on_project_enum_with_other_options_exits_2(monkeypatch, capsys):
    fake = FakeAsana(on_project=[{"gid": "5", "name": "Risk", "resource_subtype": "enum",
                                  "enum_options": [{"name": "High", "enabled": True},
                                                   {"name": "Old", "enabled": False}]}])
    assert exits(monkeypatch, fake, "--name", "Risk", "--type", "enum",
                 "--option", "High", "--option", "Low") == 2
    err = capsys.readouterr().err
    assert "['High']" in err and "['High', 'Low']" in err and "add_enum_option.py" in err
    assert fake.posts == []


def test_already_on_project_enum_with_same_options_is_ok(monkeypatch, capsys):
    fake = FakeAsana(on_project=[{"gid": "5", "name": "Risk", "resource_subtype": "enum",
                                  "enum_options": [{"name": "Low", "enabled": True},
                                                   {"name": "High", "enabled": True}]}])
    run(monkeypatch, fake, "--name", "Risk", "--type", "enum", "--option", "High", "--option", "Low")
    assert "ALREADY_ON_PROJECT" in capsys.readouterr().out and fake.posts == []


def test_already_on_project_precision_mismatch_exits_2(monkeypatch, capsys):
    fake = FakeAsana(on_project=[{"gid": "5", "name": "Score", "resource_subtype": "number", "precision": 1}])
    assert exits(monkeypatch, fake, "--name", "Score", "--type", "number") == 2
    assert "precision is 1, want 0" in capsys.readouterr().err
    run(monkeypatch, fake, "--name", "Score", "--type", "number", "--precision", "1")
    assert "ALREADY_ON_PROJECT" in capsys.readouterr().out and fake.posts == []


def test_reused_number_with_other_precision_is_refused(monkeypatch):
    fake = FakeAsana(workspace=[{"gid": "6", "name": "Score", "resource_subtype": "number", "precision": 3}])
    assert exits(monkeypatch, fake, "--name", "Score", "--type", "number", "--precision", "2") == 2
    assert fake.posts == []


def test_reuses_workspace_field_and_attaches_after_the_setting_gid(monkeypatch, capsys):
    fake = FakeAsana(on_project=[{"gid": "10", "name": "A", "resource_subtype": "text"},
                                 {"gid": "11", "name": "B", "resource_subtype": "text"}],
                     workspace=[{"gid": "6", "name": "Risk", "resource_subtype": "date"}])
    run(monkeypatch, fake, "--name", "Risk", "--type", "date", "--insert-after-field", "11")
    # insert_after is the SETTING gid of field 11, not the field gid
    assert fake.posts == [(f"/projects/{PROJECT}/addCustomFieldSetting",
                           {"data": {"custom_field": "6", "is_important": True, "insert_after": "s11"}})]
    out = capsys.readouterr().out
    assert "REUSE field_gid=6" in out and "FIELD_GID=6" in out


def test_insert_after_a_field_not_on_the_project_is_refused_before_any_write(monkeypatch, capsys):
    fake = FakeAsana(on_project=[{"gid": "10", "name": "A", "resource_subtype": "text"}],
                     workspace=[{"gid": "6", "name": "Risk", "resource_subtype": "date"}])
    assert exits(monkeypatch, fake, "--name", "Risk", "--type", "date", "--insert-after-field", "99") == 2
    assert fake.posts == []
    assert "not a field on the project" in capsys.readouterr().err


def test_workspace_type_mismatch_and_duplicates_exit_2(monkeypatch):
    fake = FakeAsana(workspace=[{"gid": "6", "name": "Risk", "resource_subtype": "text"}])
    assert exits(monkeypatch, fake, "--name", "Risk", "--type", "date") == 2 and fake.posts == []
    fake = FakeAsana(workspace=[{"gid": "6", "name": "Risk", "resource_subtype": "date"},
                                {"gid": "7", "name": "Risk", "resource_subtype": "date"}])
    assert exits(monkeypatch, fake, "--name", "Risk", "--type", "date") == 2 and fake.posts == []


def test_reused_enum_with_other_options_is_refused_before_any_write(monkeypatch):
    fake = FakeAsana(workspace=[{"gid": "6", "name": "Status", "resource_subtype": "enum",
                                 "enum_options": [{"name": "Open", "enabled": True}]}])
    assert exits(monkeypatch, fake, "--name", "Status", "--type", "enum",
                 "--option", "Open", "--option", "Closed") == 2
    assert fake.posts == []


def test_name_match_is_case_sensitive(monkeypatch, capsys):
    fake = FakeAsana(workspace=[{"gid": "6", "name": "risk", "resource_subtype": "text"}])
    run(monkeypatch, fake, "--name", "Risk", "--type", "text")
    assert fake.posts[0][0] == "/custom_fields"
    assert "OK field_gid=900" in capsys.readouterr().out


def test_create_attach_and_read_back_ok(monkeypatch, capsys):
    fake = FakeAsana()
    run(monkeypatch, fake, "--name", "Score", "--type", "number", "--precision", "2",
        "--description", "How many")
    assert fake.posts[0] == ("/custom_fields", {"data": {
        "workspace": WS, "name": "Score", "resource_subtype": "number", "precision": 2,
        "description": "How many"}})
    assert fake.posts[1] == (f"/projects/{PROJECT}/addCustomFieldSetting",
                             {"data": {"custom_field": "900", "is_important": True}})
    out = capsys.readouterr().out
    assert "OK field_gid=900" in out and "\nFIELD_GID=900\n" in "\n" + out


def test_enum_options_are_sent(monkeypatch, capsys):
    fake = FakeAsana()
    run(monkeypatch, fake, "--name", "Risk", "--type", "enum", "--option", "High", "--option", "Low")
    assert fake.posts[0][1]["data"]["enum_options"] == [{"name": "High"}, {"name": "Low"}]
    assert "FIELD_GID=900" in capsys.readouterr().out


def test_option_refused_for_text_and_missing_for_enum(monkeypatch, capsys):
    fake = FakeAsana()
    assert exits(monkeypatch, fake, "--name", "Risk", "--type", "text", "--option", "A") == 2
    assert "--option is only for enum" in capsys.readouterr().err
    assert exits(monkeypatch, fake, "--name", "Risk", "--type", "enum") == 2
    assert fake.posts == []


def test_precision_refused_for_non_number(monkeypatch):
    assert exits(monkeypatch, FakeAsana(), "--name", "Risk", "--type", "text", "--precision", "1") == 2


def test_dry_run_writes_nothing(monkeypatch, capsys):
    fake = FakeAsana()
    run(monkeypatch, fake, "--name", "Risk", "--type", "enum", "--option", "High", "--dry-run")
    assert fake.posts == []
    out = capsys.readouterr().out
    assert "POST /custom_fields" in out and "addCustomFieldSetting" in out and '"High"' in out


def test_attach_failure_gives_partial(monkeypatch, capsys):
    fake = FakeAsana(fail_attach=True)
    assert exits(monkeypatch, fake, "--name", "Risk", "--type", "text") == 1
    captured = capsys.readouterr()
    assert "PARTIAL field_gid=900 created but not attached: re-run to attach" in captured.out
    assert "attach raised RuntimeError" in captured.err
    # the re-run reuses the field
    fake.fail_attach = False
    run(monkeypatch, fake, "--name", "Risk", "--type", "text")
    assert [p for p, _ in fake.posts].count("/custom_fields") == 1
    assert "REUSE field_gid=900" in capsys.readouterr().out


def test_partial_on_a_reused_field_does_not_say_created(monkeypatch, capsys):
    fake = FakeAsana(workspace=[{"gid": "6", "name": "Risk", "resource_subtype": "text"}], fail_attach=True)
    assert exits(monkeypatch, fake, "--name", "Risk", "--type", "text") == 1
    out = capsys.readouterr().out
    assert "PARTIAL field_gid=6 not attached: re-run to attach" in out and "created" not in out


def test_attach_raises_but_landed_is_ok(monkeypatch, capsys):
    fake = FakeAsana(attach_lands_but_raises=True)
    run(monkeypatch, fake, "--name", "Risk", "--type", "text")
    out = capsys.readouterr().out
    assert "OK field_gid=900" in out and "PARTIAL" not in out


def test_lost_create_that_landed_is_reconciled(monkeypatch, capsys):
    fake = FakeAsana(lose_create=True)
    run(monkeypatch, fake, "--name", "Risk", "--type", "text")
    out = capsys.readouterr().out
    assert "Reconciled: field exists" in out and "OK field_gid=900" in out


def test_lost_create_that_did_not_land_fails(monkeypatch, capsys):
    fake = FakeAsana(lose_create=True, lose_create_but_land=False)
    assert exits(monkeypatch, fake, "--name", "Risk", "--type", "text") == 1
    assert "FAILED" in capsys.readouterr().err


def test_reconciled_field_with_wrong_shape_fails_before_attaching(monkeypatch, capsys):
    class Wrong(FakeAsana):
        def request(self, method, path, token, data=None, params=None):
            try:
                return super().request(method, path, token, data=data, params=params)
            finally:
                if method == "POST" and path == "/custom_fields":
                    self.workspace[-1]["resource_subtype"] = "date"  # landed as another type

    fake = Wrong(lose_create=True)
    assert exits(monkeypatch, fake, "--name", "Risk", "--type", "text") == 1
    assert "FAILED" in capsys.readouterr().err
    assert [p for p, _ in fake.posts] == ["/custom_fields"]


def test_read_back_failure_prints_unknown(monkeypatch, capsys):
    fake = FakeAsana(fail_read_after_write=True)
    assert exits(monkeypatch, fake, "--name", "Risk", "--type", "text") == 1
    assert "UNKNOWN field_gid=900: could not read back" in capsys.readouterr().err


def test_reconcile_read_failure_prints_unknown(monkeypatch, capsys):
    fake = FakeAsana(lose_create=True, fail_read_after_write=True)
    assert exits(monkeypatch, fake, "--name", "Risk", "--type", "text") == 1
    assert "UNKNOWN field_gid=none" in capsys.readouterr().err


def test_read_back_mismatch_fails(monkeypatch, capsys):
    class Dropping(FakeAsana):
        def request(self, method, path, token, data=None, params=None):
            if method == "POST" and path.endswith("addCustomFieldSetting"):
                self.posts.append((path, data))
                return {"data": {}}  # Asana ignored the write
            return super().request(method, path, token, data=data, params=params)

    assert exits(monkeypatch, Dropping(), "--name", "Risk", "--type", "text") == 1
    assert "FAILED" in capsys.readouterr().err


def test_read_back_checks_precision(monkeypatch, capsys):
    class Rounded(FakeAsana):
        def request(self, method, path, token, data=None, params=None):
            if method == "POST" and path == "/custom_fields":
                data = {"data": {**data["data"], "precision": 0}}  # Asana stored another precision
            return super().request(method, path, token, data=data, params=params)

    assert exits(monkeypatch, Rounded(), "--name", "Score", "--type", "number", "--precision", "2") == 1
    assert "precision is 0, want 2" in capsys.readouterr().err
