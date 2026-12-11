"""retire_custom_field.py: detach and keep, reads before it writes, reads back after, never deletes."""
import sys
from pathlib import Path

import pytest

import retire_custom_field

FIELD = "555"
P1, P2 = "7001", "7002"


class FakeAsana:
    def __init__(self, name="Old Risk", created_by=None, on=(P1,), tasks=None,
                 fail_rename=False, rename_lands_but_raises=False, ignore_detach=False,
                 fail_read_after_write=False, subtasks=None, fail_detach_for=()):
        self.fail_detach_for = set(fail_detach_for)  # projects whose detach POST raises (and does not land)
        self.subtasks = subtasks or {}  # task gid -> list of subtask dicts
        self.name = name
        self.created_by = {"gid": "9"} if created_by is None else created_by or None
        self.on = set(on)
        self.tasks = tasks or {}  # project gid -> list of task dicts
        self.fail_rename = fail_rename
        self.rename_lands_but_raises = rename_lands_but_raises
        self.ignore_detach = ignore_detach
        self.fail_read_after_write = fail_read_after_write
        self.writes = []

    def page(self, rows, params):
        """Serve a list in two pages (when it has 2+ rows) so the pagination loop is covered."""
        if len(rows) < 2:
            return {"data": rows}
        if (params or {}).get("offset") == "1":
            return {"data": rows[1:]}
        return {"data": rows[:1], "next_page": {"offset": "1"}}

    def request(self, method, path, token, data=None, params=None):
        if method == "GET":
            if self.fail_read_after_write and self.writes:
                raise RuntimeError("read failed")
            if path == f"/custom_fields/{FIELD}":
                return {"data": {"name": self.name, "resource_subtype": "text",
                                 "created_by": self.created_by}}
            for p in (P1, P2):
                if path == f"/projects/{p}/custom_field_settings":
                    rows = [{"custom_field": {"gid": "1"}}]
                    if p in self.on:
                        rows.append({"custom_field": {"gid": FIELD}})
                    return self.page(rows, params)
                if path == f"/projects/{p}/tasks":
                    return self.page(self.tasks.get(p, []), params)
            if path.startswith("/tasks/") and path.endswith("/subtasks"):
                return self.page(self.subtasks.get(path.split("/")[2], []), params)
            raise AssertionError(f"unexpected GET {path}")
        assert method in ("PUT", "POST"), f"unexpected {method}"
        self.writes.append((method, path, data))
        if method == "PUT":
            assert path == f"/custom_fields/{FIELD}"
            if self.fail_rename:
                raise RuntimeError("boom")
            self.name = data["data"]["name"]
            if self.rename_lands_but_raises:
                raise RuntimeError("response lost")
            return {"data": {}}
        project = path.split("/")[2]
        assert path.endswith("/removeCustomFieldSetting")
        if project in self.fail_detach_for:
            raise RuntimeError("detach boom")
        if not self.ignore_detach:
            self.on.discard(project)
        return {"data": {}}


def task(gid, value, field=FIELD):
    return {"gid": gid, "custom_fields": [{"gid": "1", "display_value": "x"},
                                          {"gid": field, "display_value": value}]}


def run(monkeypatch, fake, *argv, fetched=None):
    def fetch(**kwargs):
        if fetched is not None:
            fetched.append(kwargs)
        return "token"

    monkeypatch.setattr(retire_custom_field, "request", fake.request)
    monkeypatch.setattr(retire_custom_field, "fetch_token", fetch)
    monkeypatch.setattr(sys, "argv", ["retire_custom_field.py", FIELD, *argv])
    retire_custom_field.main()


def exits(monkeypatch, fake, *argv, **kw):
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, fake, *argv, **kw)
    return e.value.code


def test_detach_with_mark_renames_then_detaches(monkeypatch, capsys):
    fake = FakeAsana(on=(P1, P2), tasks={P1: [task("t1", None), task("t2", "")]})
    run(monkeypatch, fake, "--project", P1, "--project", P2, "--mark")
    assert fake.writes == [
        ("PUT", f"/custom_fields/{FIELD}", {"data": {"name": "[Archiving] Old Risk"}}),
        ("POST", f"/projects/{P1}/removeCustomFieldSetting", {"data": {"custom_field": FIELD}}),
        ("POST", f"/projects/{P2}/removeCustomFieldSetting", {"data": {"custom_field": FIELD}}),
    ]
    out = capsys.readouterr().out
    assert f"OK field_gid={FIELD}" in out and f"\nFIELD_GID={FIELD}\n" in "\n" + out
    assert f"detach requested for project {P1}" in out
    assert f"detached: project {P1}" in out and f"detached: project {P2}" in out


def test_dry_run_reads_but_writes_nothing(monkeypatch, capsys):
    fake = FakeAsana()
    run(monkeypatch, fake, "--project", P1, "--mark", "--dry-run")
    assert fake.writes == []
    out = capsys.readouterr().out
    assert f"PUT /custom_fields/{FIELD}" in out and "removeCustomFieldSetting" in out
    assert "[Archiving] Old Risk" in out


def test_expect_name_mismatch_refuses(monkeypatch, capsys):
    fake = FakeAsana()
    assert exits(monkeypatch, fake, "--project", P1, "--expect-name", "Something Else") == 2
    assert fake.writes == []
    assert "not 'Something Else'" in capsys.readouterr().err


def test_expect_name_ignores_an_existing_prefix(monkeypatch):
    fake = FakeAsana(name="[Archiving] Old Risk")
    run(monkeypatch, fake, "--project", P1, "--mark", "--expect-name", "Old Risk")
    assert [w[0] for w in fake.writes] == ["POST"]
    fake = FakeAsana(name="Old Risk")
    run(monkeypatch, fake, "--project", P1, "--expect-name", "[Archiving] Old Risk")
    assert len(fake.writes) == 1


def test_expect_name_matches_a_stored_name_with_trailing_space(monkeypatch):
    fake = FakeAsana(name="Old Risk ")
    run(monkeypatch, fake, "--project", P1, "--expect-name", " Old Risk")
    assert len(fake.writes) == 1
    fake = FakeAsana(name="[Archiving] Old Risk ")
    run(monkeypatch, fake, "--project", P1, "--expect-name", "Old Risk")
    assert len(fake.writes) == 1


def test_existing_prefix_is_matched_case_insensitively(monkeypatch, capsys):
    fake = FakeAsana(name="[archiving] Old Risk")
    run(monkeypatch, fake, "--project", P1, "--mark", "--expect-name", "Old Risk")
    assert [w[0] for w in fake.writes] == ["POST"]  # no rename, so no double prefix
    assert fake.name == "[archiving] Old Risk"
    assert "already marked" in capsys.readouterr().out
    fake = FakeAsana(name="Old Risk")
    run(monkeypatch, fake, "--project", P1, "--expect-name", "[ARCHIVING] Old Risk")
    assert len(fake.writes) == 1


def test_rename_writes_the_canonical_prefix(monkeypatch):
    fake = FakeAsana(name="Old Risk")
    run(monkeypatch, fake, "--project", P1, "--mark")
    assert fake.name == "[Archiving] Old Risk"


def test_one_detach_raising_does_not_stop_the_next_project(monkeypatch, capsys):
    fake = FakeAsana(on=(P1, P2), fail_detach_for={P1})
    assert exits(monkeypatch, fake, "--project", P1, "--project", P2) == 1
    captured = capsys.readouterr()
    assert "FAILED" in captured.err and f"project {P1} still lists the field" in captured.err
    assert f"project {P2} still lists" not in captured.err
    assert P2 not in fake.on and P1 in fake.on
    assert f"detached: project {P2}" in captured.out
    assert f"detached: project {P1}" not in captured.out


def test_read_back_of_the_field_failing_after_rename_is_unknown(monkeypatch, capsys):
    fake = FakeAsana(fail_read_after_write=True)
    assert exits(monkeypatch, fake, "--project", P1, "--mark") == 1
    assert "UNKNOWN" in capsys.readouterr().err
    assert [w[0] for w in fake.writes] == ["PUT"]  # no detach POST


def test_a_zero_string_value_counts_as_held(monkeypatch, capsys):
    fake = FakeAsana(tasks={P1: [task("t1", "0")]})
    assert exits(monkeypatch, fake, "--project", P1) == 2
    assert fake.writes == []
    assert "t1" in capsys.readouterr().err


def test_value_on_a_nested_subtask_refuses(monkeypatch, capsys):
    # The project task is empty; a sub-subtask (not in the project) holds the value.
    fake = FakeAsana(tasks={P1: [task("t1", "")]},
                     subtasks={"t1": [task("s1", None)], "s1": [task("s2", "High")]})
    assert exits(monkeypatch, fake, "--project", P1) == 2
    assert fake.writes == []
    assert "s2" in capsys.readouterr().err


def test_values_present_refuses_and_lists_at_most_ten(monkeypatch, capsys):
    tasks = [task(f"t{i}", "High") for i in range(12)]
    fake = FakeAsana(tasks={P1: tasks})
    assert exits(monkeypatch, fake, "--project", P1, "--mark") == 2
    assert fake.writes == []
    err = capsys.readouterr().err
    assert "12 task(s)" in err and "t9" in err and "t10" not in err and "--allow-values" in err


def test_allow_values_proceeds(monkeypatch, capsys):
    fake = FakeAsana(tasks={P1: [task("t1", "High")]})
    run(monkeypatch, fake, "--project", P1, "--allow-values")
    assert [w[1] for w in fake.writes] == [f"/projects/{P1}/removeCustomFieldSetting"]
    assert "OK" in capsys.readouterr().out


def test_value_in_another_field_does_not_block(monkeypatch):
    fake = FakeAsana(tasks={P1: [task("t1", "High", field="999")]})
    run(monkeypatch, fake, "--project", P1)
    assert len(fake.writes) == 1


def test_already_marked_and_detached_is_a_no_op_ok(monkeypatch, capsys):
    fake = FakeAsana(name="[Archiving] Old Risk", on=())
    run(monkeypatch, fake, "--project", P1, "--mark")
    assert fake.writes == []
    out = capsys.readouterr().out
    assert "already marked" in out and f"ALREADY_DETACHED project={P1}" in out and "OK" in out


def test_re_run_after_success_changes_nothing(monkeypatch):
    fake = FakeAsana()
    run(monkeypatch, fake, "--project", P1, "--mark")
    n = len(fake.writes)
    run(monkeypatch, fake, "--project", P1, "--mark")
    assert len(fake.writes) == n


def test_asana_created_field_refuses_mark(monkeypatch, capsys):
    fake = FakeAsana(created_by=False)
    assert exits(monkeypatch, fake, "--project", P1, "--mark") == 2
    assert fake.writes == []
    assert "created by Asana" in capsys.readouterr().err


def test_asana_created_field_detach_only_works(monkeypatch, capsys):
    fake = FakeAsana(created_by=False)
    run(monkeypatch, fake, "--project", P1)
    assert [w[0:2] for w in fake.writes] == [("POST", f"/projects/{P1}/removeCustomFieldSetting")]
    assert "OK" in capsys.readouterr().out


def test_detach_not_applied_fails_on_read_back(monkeypatch, capsys):
    fake = FakeAsana(ignore_detach=True)
    assert exits(monkeypatch, fake, "--project", P1) == 1
    captured = capsys.readouterr()
    err, out = captured.err, captured.out
    assert "FAILED" in err and f"project {P1} still lists the field" in err
    assert f"detached: project {P1}" not in out  # the request alone is not a success claim
    assert f"detach requested for project {P1}" in out


def test_rename_that_does_not_land_stops_before_detaching(monkeypatch, capsys):
    fake = FakeAsana(fail_rename=True)
    assert exits(monkeypatch, fake, "--project", P1, "--mark") == 1
    assert [w[0] for w in fake.writes] == ["PUT"]  # no blind retry, no detach
    assert "FAILED" in capsys.readouterr().err


def test_rename_that_landed_but_raised_is_reconciled(monkeypatch, capsys):
    fake = FakeAsana(rename_lands_but_raises=True)
    run(monkeypatch, fake, "--project", P1, "--mark")
    assert [w[0] for w in fake.writes] == ["PUT", "POST"]
    assert "OK" in capsys.readouterr().out


def test_read_failure_after_write_prints_unknown(monkeypatch, capsys):
    fake = FakeAsana(fail_read_after_write=True)
    assert exits(monkeypatch, fake, "--project", P1) == 1
    assert "UNKNOWN" in capsys.readouterr().err


def test_pagination_is_followed_for_tasks(monkeypatch, capsys):
    fake = FakeAsana(tasks={P1: [task("t1", None), task("t2", "High")]})  # the value is on page 2
    assert exits(monkeypatch, fake, "--project", P1) == 2
    assert "t2" in capsys.readouterr().err


def test_bad_gid_is_a_usage_error(monkeypatch):
    assert exits(monkeypatch, FakeAsana(), "--project", "12ab") == 2


def test_token_options_pass_through(monkeypatch):
    seen = []
    run(monkeypatch, FakeAsana(), "--project", P1,
        "--token-secret", "my-pat", "--token-project", "my-proj", fetched=seen)
    assert seen == [{"secret_name": "my-pat", "project": "my-proj"}]


def test_default_token_when_no_options(monkeypatch):
    seen = []
    run(monkeypatch, FakeAsana(), "--project", P1, fetched=seen)
    assert seen == [{}]


def test_empty_token_secret_refused_before_any_io(monkeypatch):
    fake = FakeAsana()
    seen = []
    code = exits(monkeypatch, fake, "--project", P1, "--token-secret", "", fetched=seen)
    assert "empty" in str(code)
    assert fake.writes == [] and seen == []


def test_script_has_no_delete_call():
    source = (Path(retire_custom_field.__file__)).read_text()
    assert '"DELETE"' not in source and "'DELETE'" not in source
