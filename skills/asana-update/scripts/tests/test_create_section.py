"""create_section.py: reads the sections first, never duplicates, reads them back after the write."""
import json
import sys

import pytest

import create_section

PROJECT = "7770001"


class FakeAsana:
    def __init__(self, sections, drop_write=False, bare_list=False):
        self.sections = [dict(s) for s in sections]
        self.drop_write = drop_write  # positive control: a write Asana silently ignores
        self.bare_list = bare_list
        self.page_size = 0  # 0 = one page; set it to make the fake answer in pages
        self.posts = []

    def request(self, method, path, token, data=None, params=None):
        assert path == f"/projects/{PROJECT}/sections"
        if method == "GET":
            assert {k: v for k, v in params.items() if k != "offset"} == {"opt_fields": "name", "limit": 100}
            rows = [dict(s) for s in self.sections]
            if self.bare_list:
                return rows
            if not self.page_size:
                return {"data": rows}
            start = int(params.get("offset", 0))
            page = rows[start:start + self.page_size]
            more = start + self.page_size < len(rows)
            return {"data": page, "next_page": {"offset": str(start + self.page_size)} if more else None}
        assert method == "POST"
        self.posts.append(data)
        if not self.drop_write:
            new = {"gid": "999", "name": data["data"]["name"]}
            after = data["data"].get("insert_after")
            idx = next((i + 1 for i, s in enumerate(self.sections) if s["gid"] == after), len(self.sections))
            self.sections.insert(idx, new)
        return {"data": {"gid": "999"}}


def run(monkeypatch, fake, *argv):
    monkeypatch.setattr(create_section, "request", fake.request)
    monkeypatch.setattr(create_section, "fetch_token", lambda **kwargs: "token")
    monkeypatch.setattr(sys, "argv", ["create_section.py", PROJECT, *argv])
    create_section.main()


SECTIONS = [{"gid": "1", "name": "Backlog"}, {"gid": "2", "name": "Doing"}]


def test_creates_after_named_section_and_confirms(monkeypatch, capsys):
    fake = FakeAsana(SECTIONS)
    run(monkeypatch, fake, "--name", "  🎓 Courses ", "--after", "Backlog")
    assert fake.posts == [{"data": {"name": "🎓 Courses", "insert_after": "1"}}]
    assert [s["name"] for s in fake.sections] == ["Backlog", "🎓 Courses", "Doing"]
    assert "SECTION_GID=999" in capsys.readouterr().out


def test_creates_at_end_and_reads_a_bare_list(monkeypatch, capsys):
    fake = FakeAsana(SECTIONS, bare_list=True)
    run(monkeypatch, fake, "--name", "Done")
    assert fake.posts == [{"data": {"name": "Done"}}]
    assert "SECTION_GID=999" in capsys.readouterr().out


def test_existing_name_adds_nothing(monkeypatch, capsys):
    fake = FakeAsana(SECTIONS)
    run(monkeypatch, fake, "--name", "Doing")
    assert fake.posts == []
    assert "already present: SECTION_GID=2" in capsys.readouterr().out


def test_unknown_after_refuses_before_any_write(monkeypatch, capsys):
    fake = FakeAsana(SECTIONS)
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, fake, "--name", "Done", "--after", "Nope")
    assert e.value.code == 2 and fake.posts == []
    assert "matches 0 sections; nothing added" in capsys.readouterr().err


def test_silently_dropped_write_fails(monkeypatch, capsys):
    fake = FakeAsana(SECTIONS, drop_write=True)
    with pytest.raises(SystemExit) as e:
        run(monkeypatch, fake, "--name", "Done")
    assert e.value.code == 1
    assert "FAILED" in capsys.readouterr().err


def test_dry_run_touches_nothing(monkeypatch, capsys):
    def no_io(*a, **k):
        raise AssertionError("a dry run must not touch Asana or the secret store")
    monkeypatch.setattr(create_section, "request", no_io)
    monkeypatch.setattr(create_section, "fetch_token", no_io)
    monkeypatch.setattr(sys, "argv", ["create_section.py", PROJECT, "--name", "Done", "--dry-run"])
    create_section.main()
    assert json.loads(capsys.readouterr().out) == {"data": {"name": "Done"}}


def test_bad_project_gid_is_a_usage_error(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["create_section.py", "abc", "--name", "x"])
    with pytest.raises(SystemExit) as e:
        create_section.main()
    assert e.value.code == 2
    assert "error: bad project" in capsys.readouterr().err


def test_existing_name_on_a_later_page_adds_nothing(monkeypatch, capsys):
    fake = FakeAsana(SECTIONS + [{"gid": "3", "name": "Courses"}])
    fake.page_size = 2  # "Courses" is on the second page
    run(monkeypatch, fake, "--name", "Courses")
    assert fake.posts == []
    assert "already present: SECTION_GID=3" in capsys.readouterr().out
