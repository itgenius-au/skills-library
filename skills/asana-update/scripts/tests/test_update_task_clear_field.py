"""update_task.py --clear-field: set an enum / text / number / date field to empty (null),
reading the task before (fail closed) and after (confirm it is empty)."""
import json
import sys

import pytest

import update_task

TASK = "1234567890"
FIELD = "5550001"
OTHER = "5550002"


def field(gid, name, display=None, enum=None):
    return {"gid": gid, "name": name, "display_value": display,
            "enum_value": {"gid": "9"} if enum else None, "multi_enum_values": [],
            "text_value": None, "number_value": None, "date_value": None}


class FakeAsana:
    """A task with custom fields. A PUT with null empties the field, unless ignore_clear is set
    (the positive control: a write Asana silently ignores)."""

    def __init__(self, fields, ignore_clear=False, fail_second_read=False):
        self.fields = {f["gid"]: dict(f) for f in fields}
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
            assert "custom_fields.display_value" in params["opt_fields"]
            return {"data": {"custom_fields": [dict(f) for f in self.fields.values()]}}
        assert method == "PUT"
        self.puts.append(data)
        if not self.ignore_clear:
            for gid, value in data["data"].get("custom_fields", {}).items():
                if value is None:
                    self.fields[gid] = field(gid, self.fields[gid]["name"])
        return {"data": {"name": "A task"}}


def run(monkeypatch, fake, *argv):
    monkeypatch.setattr(update_task, "request", fake.request)
    monkeypatch.setattr(update_task, "fetch_token", lambda **kwargs: "token")
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, *argv])
    update_task.main()


def set_field():
    return field(FIELD, "An enum field", display="Hold", enum=True)


def test_dry_run_sends_null_and_touches_nothing(monkeypatch, capsys):
    def no_io(*a, **k):
        raise AssertionError("a dry run must not touch Asana or the secret store")
    monkeypatch.setattr(update_task, "request", no_io)
    monkeypatch.setattr(update_task, "fetch_token", no_io)
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, "--clear-field", FIELD, "--dry-run"])
    update_task.main()
    assert json.loads(capsys.readouterr().out) == {"data": {"custom_fields": {FIELD: None}}}


def test_clear_writes_null_and_confirms_empty(monkeypatch, capsys):
    fake = FakeAsana([set_field(), field(OTHER, "Other", display="Keep", enum=True)])
    run(monkeypatch, fake, "--clear-field", FIELD)
    out = capsys.readouterr().out
    assert fake.puts == [{"data": {"custom_fields": {FIELD: None}}}]
    assert "Clearing An enum field (5550001); old value: Hold" in out
    assert "Cleared: An enum field (5550001) is now empty" in out
    assert fake.fields[OTHER]["display_value"] == "Keep"  # the other field is untouched
    assert fake.reads == 2


def test_clear_combines_with_a_custom_field(monkeypatch, capsys):
    fake = FakeAsana([set_field(), field(OTHER, "Other")])
    run(monkeypatch, fake, "--clear-field", FIELD, "--custom-field", f"{OTHER}=77")
    assert fake.puts[0]["data"]["custom_fields"] == {OTHER: "77", FIELD: None}


def test_gid_not_on_the_task_is_refused_and_nothing_is_written(monkeypatch, capsys):
    fake = FakeAsana([set_field()])
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--clear-field", "9999999")
    assert "not a custom field" in str(exc.value)
    assert fake.puts == []


def test_positive_control_a_field_still_set_after_the_write_fails(monkeypatch, capsys):
    fake = FakeAsana([set_field()], ignore_clear=True)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--clear-field", FIELD)
    assert "FAILED" in str(exc.value) and FIELD in str(exc.value)


def test_unreadable_read_back_is_uncertain(monkeypatch, capsys):
    fake = FakeAsana([set_field()], fail_second_read=True)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--clear-field", FIELD)
    assert "UNCERTAIN" in str(exc.value)


def test_already_empty_field_reports_empty_old_value(monkeypatch, capsys):
    fake = FakeAsana([field(FIELD, "An enum field")])
    run(monkeypatch, fake, "--clear-field", FIELD)
    assert "old value: (empty)" in capsys.readouterr().out


def test_same_field_in_clear_and_custom_field_is_refused(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, "--clear-field", FIELD,
                                      "--custom-field", f"{FIELD}=1", "--dry-run"])
    with pytest.raises(SystemExit):
        update_task.main()
    assert "--clear-field" in capsys.readouterr().err


def test_clear_field_must_be_a_gid(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, "--clear-field", "Billing hold", "--dry-run"])
    with pytest.raises(SystemExit) as exc:
        update_task.main()
    assert exc.value.code == 2
    assert "bad --clear-field" in capsys.readouterr().err


def test_clear_field_is_repeatable(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, "--clear-field", FIELD,
                                      "--clear-field", OTHER, "--dry-run"])
    update_task.main()
    out = json.loads(capsys.readouterr().out)
    assert out["data"]["custom_fields"] == {FIELD: None, OTHER: None}


@pytest.mark.parametrize("extra", [
    {"enum_value": {"gid": "9"}},
    {"multi_enum_values": [{"gid": "9"}]},
    {"text_value": "x"},
    {"number_value": 0},
    {"date_value": {"date": "2026-11-05"}},
])
def test_each_typed_value_alone_counts_as_set(extra):
    assert not update_task.field_is_empty({**field(FIELD, "F"), **extra})


def test_an_empty_field_of_every_type_counts_as_empty():
    assert update_task.field_is_empty(field(FIELD, "F"))


def test_field_missing_from_the_read_back_is_not_confirmed(monkeypatch, capsys):
    class Vanishing(FakeAsana):
        def request(self, method, path, token, data=None, params=None):
            out = super().request(method, path, token, data=data, params=params)
            if method == "GET" and self.reads == 2:
                out["data"]["custom_fields"] = []
            return out

    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, Vanishing([set_field()]), "--clear-field", FIELD)
    assert "FAILED" in str(exc.value)


def test_unreadable_pre_read_writes_nothing(monkeypatch, capsys):
    class NoRead(FakeAsana):
        def request(self, method, path, token, data=None, params=None):
            if method == "GET":
                raise RuntimeError("Asana request failed after 5 attempts")
            return super().request(method, path, token, data=data, params=params)

    fake = NoRead([set_field()])
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--clear-field", FIELD)
    assert "nothing written" in str(exc.value)
    assert fake.puts == []


def test_clear_and_multi_field_on_the_same_gid_are_refused(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["update_task.py", TASK, "--multi-field", f"{FIELD}=1,2",
                                      "--clear-field", FIELD, "--dry-run"])
    with pytest.raises(SystemExit):
        update_task.main()
    assert "--clear-field" in capsys.readouterr().err
