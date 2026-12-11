"""Add a project to a portfolio; no real Asana calls."""
import pytest

import _asana
import add_portfolio_item as api

PORTFOLIO = "1200000000000010"
PROJECT = "1200000000000011"
ARGS = ["--portfolio", PORTFOLIO, "--project", PROJECT]


class FakeAsana:
    def __init__(self, present=False, lands=True, read_fails_after_write=False, write_fails=False):
        self.present = present
        self.lands = lands
        self.read_fails_after_write = read_fails_after_write
        self.write_fails = write_fails
        self.calls = []
        self.written = False

    def items(self, with_project):
        # One combined list (the live run proved paging past 100 items).
        first = [{"gid": "1200000000000099", "name": "Other project", "resource_type": "project"}]
        second = [{"gid": PROJECT, "name": "GWM - example.com", "resource_type": "project"}] if with_project else []
        return first + second

    def __call__(self, method, path, token, data=None, params=None):
        assert token == "fake-token"
        self.calls.append((method, path, data, params))
        if method == "GET" and path == f"/projects/{PROJECT}":
            return {"data": {"gid": PROJECT, "name": "GWM - example.com"}}
        if method == "GET" and path == f"/portfolios/{PORTFOLIO}":
            return {"data": {"gid": PORTFOLIO, "name": "Projects"}}
        if method == "POST" and path == f"/portfolios/{PORTFOLIO}/addItem":
            self.written = True
            if self.write_fails:
                raise RuntimeError("write boom")
            return {"data": {}}
        raise AssertionError(f"unexpected request: {method} {path}")

    def paginate(self, path, token, params=None):
        assert path == f"/portfolios/{PORTFOLIO}/items"
        self.calls.append(("PAGINATE", path, None, params))
        if self.written and self.read_fails_after_write:
            raise RuntimeError("boom")
        if self.written:
            return self.items(self.present or self.lands)
        return self.items(self.present)

    def writes(self):
        return [c for c in self.calls if c[0] == "POST"]


@pytest.fixture
def setup(monkeypatch):
    def install(fake):
        monkeypatch.setattr(_asana, "fetch_token", lambda **kw: "fake-token")
        monkeypatch.setattr(_asana, "request", fake)
        monkeypatch.setattr(_asana, "paginate", fake.paginate)
    return install


def test_already_in_portfolio_writes_nothing(setup, capsys):
    fake = FakeAsana(present=True)
    setup(fake)
    assert api.main(ARGS) == 0
    assert capsys.readouterr().out.strip() == "ALREADY GWM - example.com in Projects"
    assert fake.writes() == []


def test_project_is_added_and_read_back(setup, capsys):
    fake = FakeAsana()
    setup(fake)
    assert api.main(ARGS) == 0
    assert fake.writes() == [("POST", f"/portfolios/{PORTFOLIO}/addItem", {"data": {"item": PROJECT}}, None)]
    assert capsys.readouterr().out.strip() == "ADDED GWM - example.com to Projects"


def test_readback_without_the_project_fails(setup, capsys):
    fake = FakeAsana(lands=False)
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        api.main(ARGS)
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert out.startswith("FAILED") and "ADDED" not in out


def test_readback_that_cannot_run_is_uncertain(setup, capsys):
    fake = FakeAsana(read_fails_after_write=True)
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        api.main(ARGS)
    assert exc.value.code == 4
    assert capsys.readouterr().out.startswith("UNCERTAIN")


def test_failed_write_is_reported(setup, capsys):
    fake = FakeAsana(write_fails=True, lands=False)
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        api.main(ARGS)
    assert exc.value.code == 1 and "write failed" in capsys.readouterr().out


def test_dry_run_reads_and_writes_nothing(setup, capsys):
    fake = FakeAsana()
    setup(fake)
    assert api.main([*ARGS, "--dry-run"]) == 0
    assert f"DRY_RUN POST /portfolios/{PORTFOLIO}/addItem" in capsys.readouterr().out
    assert fake.writes() == []


def test_urls_are_accepted(setup):
    fake = FakeAsana(present=True)
    setup(fake)
    assert api.main(["--portfolio", f"https://app.asana.com/0/portfolio/{PORTFOLIO}/list",
                     "--project", f"https://app.asana.com/0/{PROJECT}/list"]) == 0


def test_draft_first_config_blocks_a_live_write_without_approved(setup, monkeypatch):
    import _defaults
    d, problem = _defaults.parse({"post_mode": "draft-first"})
    monkeypatch.setattr(_asana, "WRITE_DEFAULTS", d)
    monkeypatch.setattr(_asana, "WRITE_DEFAULTS_PROBLEM", problem)
    fake = FakeAsana()
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        api.main(ARGS)
    assert "draft-first" in str(exc.value)
    assert fake.writes() == []
    api.main([*ARGS, "--approved"])
    assert len(fake.writes()) == 1


def test_workspace_style_links_are_read_and_bad_links_refused():
    assert api._gid(f"https://app.asana.com/1/1200000000000000/portfolio/{PORTFOLIO}/list", "portfolio") == PORTFOLIO
    assert api._gid(f"https://app.asana.com/1/1200000000000000/project/{PROJECT}/list", "project") == PROJECT
    for value, kind in (("https://app.asana.com/0/0/3333333333333/f", "project"),
                        (f"https://app.asana.com/1/1200000000000000/portfolio/{PORTFOLIO}/list", "project"),
                        ("not a link", "portfolio")):
        with pytest.raises(SystemExit) as exc:
            api._gid(value, kind)
        assert exc.value.code == 2


def test_task_links_in_a_project_are_refused():
    for bad in (f"https://app.asana.com/0/{PROJECT}/3333333333333/f",
                f"https://app.asana.com/1/1200000000000000/project/{PROJECT}/task/3333333333333"):
        with pytest.raises(SystemExit) as exc:
            api._gid(bad, "project")
        assert exc.value.code == 2
    assert api._gid(f"https://app.asana.com/0/{PROJECT}/list", "project") == PROJECT
