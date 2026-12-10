"""create_task.py --custom-field: custom fields set in the create request itself.

Covers creating a task with custom fields and a section in one request via create_task.py.
No network: request is faked.
"""
import json
import sys

import pytest

import _asana
import create_task

PROJECT = "1200000000000010"
SECTION = "1200000000000011"
ENUM_FIELD = "1200000000000020"
OPTION = "1200000000000021"
TEXT_FIELD = "1200000000000022"
NUM_FIELD = "1200000000000023"
DATE_FIELD = "1200000000000024"
NEW = "1200000000000099"


def run(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["create_task.py", *args])
    create_task.main()


def test_dry_run_shows_fields_and_section(monkeypatch, capsys):
    run(monkeypatch, "--project", PROJECT, "--section", SECTION, "--name", "X", "--dry-run",
        "--custom-field", f"{ENUM_FIELD}={OPTION}", "--custom-field", f"{TEXT_FIELD}=hello world",
        "--custom-field", f"{NUM_FIELD}=12.5", "--custom-field", f"{DATE_FIELD}=2026-11-20")
    out = capsys.readouterr().out
    data = json.loads(out[out.index("{"):])["data"]
    assert data["custom_fields"] == {ENUM_FIELD: OPTION, TEXT_FIELD: "hello world",
                                     NUM_FIELD: "12.5", DATE_FIELD: {"date": "2026-11-20"}}
    assert data["projects"] == [PROJECT]


def test_no_flag_no_custom_fields(monkeypatch, capsys):
    run(monkeypatch, "--project", PROJECT, "--name", "X", "--dry-run")
    assert "custom_fields" not in capsys.readouterr().out


@pytest.mark.parametrize("pair", ["nogid", "abc=1", f"{ENUM_FIELD}=", "=5",
                                  f"{DATE_FIELD}=2026-13-45"])
def test_bad_pairs_refused(monkeypatch, pair):
    with pytest.raises(SystemExit):
        run(monkeypatch, "--project", PROJECT, "--name", "X", "--dry-run", "--custom-field", pair)


def test_duplicate_field_refused(monkeypatch):
    with pytest.raises(SystemExit):
        run(monkeypatch, "--project", PROJECT, "--name", "X", "--dry-run",
            "--custom-field", f"{ENUM_FIELD}=1", "--custom-field", f"{ENUM_FIELD}=2")


def test_mode_refuses_custom_field(monkeypatch):
    with pytest.raises(SystemExit):
        run(monkeypatch, "--mode", "sprint-item", "--parent", "5", "--name", "X",
            "--dry-run", "--custom-field", f"{ENUM_FIELD}={OPTION}")


def test_real_create_posts_custom_fields(monkeypatch):
    calls = []

    def fake(method, path, token, data=None, params=None, **kw):
        calls.append((method, path, data))
        if method == "POST" and path == "/tasks":
            return {"data": {"gid": NEW}}
        if method == "GET" and path == f"/tasks/{NEW}":
            return {"data": {"gid": NEW, "parent": None, "projects": [{"gid": PROJECT}],
                             "memberships": [{"project": {"gid": PROJECT},
                                              "section": {"gid": SECTION}}]}}
        return {"data": {}}

    monkeypatch.setattr(_asana, "fetch_token", lambda **k: "tok")
    monkeypatch.setattr(_asana, "request", fake)
    monkeypatch.setattr(_asana, "paginate", lambda *a, **k: [])
    monkeypatch.setattr("time.sleep", lambda s: None)
    run(monkeypatch, "--project", PROJECT, "--section", SECTION, "--name", "X",
        "--assignee", "1", "--custom-field", f"{ENUM_FIELD}={OPTION}")
    post = next(c for c in calls if c[0] == "POST" and c[1] == "/tasks")
    assert post[2]["data"]["custom_fields"] == {ENUM_FIELD: OPTION}
    add = next(c for c in calls if c[1] == f"/tasks/{NEW}/addProject")
    assert add[0] == "POST"
    assert add[2]["data"]["project"] == PROJECT and add[2]["data"]["section"] == SECTION
