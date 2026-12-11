"""Project membership add/update; no real Asana calls."""
import pytest

import _asana
import add_project_member as apm

PROJECT = "1200000000000001"
USER = "1200000000000002"
ARGS = ["--project", PROJECT, "--user", USER, "--access", "editor"]


class FakeAsana:
    def __init__(self, level=None, after=None, read_fails_after_write=False, write_fails=False):
        self.level = level            # level before the write (None = not a member)
        self.after = after            # level the read-back shows (default: what was written)
        self.read_fails_after_write = read_fails_after_write
        self.write_fails = write_fails
        self.calls = []
        self.written = False

    def row(self, level):
        return {"data": [{"gid": "M1", "access_level": level,
                          "member": {"gid": USER, "name": "Sam Example"}, "parent": {"gid": PROJECT}}]}

    def __call__(self, method, path, token, data=None, params=None):
        assert token == "fake-token"
        self.calls.append((method, path, data, params))
        if method == "GET" and path == f"/projects/{PROJECT}":
            return {"data": {"workspace": {"gid": "WS9"}}}
        if method == "GET" and path == "/memberships":
            assert params["parent"] == PROJECT and params["member"] == USER
            if self.written and self.read_fails_after_write:
                raise RuntimeError("boom")
            if self.written:
                return self.row(self.after or self.new_level)
            return self.row(self.level) if self.level else {"data": []}
        if method in ("POST", "PUT"):
            self.written = True
            self.new_level = data["data"]["access_level"]
            if self.write_fails:
                raise RuntimeError("write boom")
            return {"data": {"gid": "M1"}}
        raise AssertionError(f"unexpected request: {method} {path}")

    def writes(self):
        return [c for c in self.calls if c[0] in ("POST", "PUT")]


@pytest.fixture
def setup(monkeypatch):
    def install(fake):
        monkeypatch.setattr(_asana, "fetch_token", lambda **kw: "fake-token")
        monkeypatch.setattr(_asana, "request", fake)
    return install


def test_already_that_level_writes_nothing(setup, capsys):
    fake = FakeAsana(level="editor")
    setup(fake)
    assert apm.main(ARGS) == 0
    assert capsys.readouterr().out.strip() == "ALREADY editor"
    assert fake.writes() == []


def test_other_level_is_updated_with_put(setup, capsys):
    fake = FakeAsana(level="viewer")
    setup(fake)
    assert apm.main(ARGS) == 0
    assert fake.writes() == [("PUT", "/memberships/M1", {"data": {"access_level": "editor"}}, None)]
    assert capsys.readouterr().out.strip() == "UPDATED Sam Example editor"


def test_non_member_is_created_with_post(setup, capsys):
    fake = FakeAsana()
    setup(fake)
    assert apm.main(ARGS) == 0
    assert fake.writes() == [("POST", "/memberships",
                              {"data": {"parent": PROJECT, "member": USER, "access_level": "editor"}}, None)]
    assert capsys.readouterr().out.strip() == "ADDED Sam Example editor"


def test_readback_mismatch_fails(setup, capsys):
    fake = FakeAsana(after="viewer")
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        apm.main(ARGS)
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert out.startswith("FAILED") and "viewer" in out and "ADDED" not in out
    assert len(fake.writes()) == 1


def test_readback_that_cannot_run_is_uncertain(setup, capsys):
    fake = FakeAsana(read_fails_after_write=True)
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        apm.main(ARGS)
    assert exc.value.code == 4
    assert capsys.readouterr().out.startswith("UNCERTAIN")
    assert len(fake.writes()) == 1


def test_failed_write_with_no_membership_is_failed(setup, capsys):
    fake = FakeAsana(write_fails=True, after="viewer")
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        apm.main(ARGS)
    assert exc.value.code == 1
    assert "write failed" in capsys.readouterr().out


def test_dry_run_writes_nothing(setup, capsys):
    fake = FakeAsana()
    setup(fake)
    assert apm.main([*ARGS, "--dry-run"]) == 0
    assert "DRY_RUN POST /memberships" in capsys.readouterr().out
    assert fake.writes() == []


def test_email_is_resolved_to_a_gid(setup, monkeypatch):
    fake = FakeAsana(level="editor")
    setup(fake)
    monkeypatch.setattr(_asana, "resolve_user_gid", lambda v, t, w=None: USER)
    assert apm.main(["--project", PROJECT, "--user", "sam@example.com", "--access", "editor"]) == 0


def test_bad_access_level_is_refused(setup):
    with pytest.raises(SystemExit):
        apm.main(["--project", PROJECT, "--user", USER, "--access", "admin"])


def test_draft_first_config_blocks_a_live_write_without_approved(setup, monkeypatch):
    import _defaults
    d, problem = _defaults.parse({"post_mode": "draft-first"})
    monkeypatch.setattr(_asana, "WRITE_DEFAULTS", d)
    monkeypatch.setattr(_asana, "WRITE_DEFAULTS_PROBLEM", problem)
    fake = FakeAsana()
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        apm.main(ARGS)
    assert "draft-first" in str(exc.value)
    assert fake.writes() == []
    apm.main([*ARGS, "--approved"])
    assert len(fake.writes()) == 1


def test_email_is_looked_up_in_the_projects_workspace(setup, monkeypatch):
    fake = FakeAsana(level="editor")
    setup(fake)
    seen = []
    monkeypatch.setattr(_asana, "resolve_user_gid", lambda v, t, w=None: seen.append(w) or USER)
    apm.main(["--project", PROJECT, "--user", "sam@example.com", "--access", "editor"])
    assert seen == ["WS9"]
