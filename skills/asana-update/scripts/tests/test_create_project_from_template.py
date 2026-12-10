"""New-style project template creation; no real Asana calls or sleeps."""
import json

import pytest

import _asana
import create_project_from_template as create

TEMPLATE = "1200000000000001"
TEAM = "1200000000000002"
PROJECT = "1200000000000003"
JOB = "1200000000000004"
NAME = "example-client.test Drive Blueprint"
ARGS = ["--template", TEMPLATE, "--name", NAME]


class FakeAsana:
    def __init__(self, duplicate=False, statuses=None, source=TEMPLATE, name=NAME, teamless_duplicate=False):
        self.calls = []
        self.duplicate = duplicate
        self.teamless_duplicate = teamless_duplicate
        self.statuses = list(statuses or ["in_progress", "succeeded"])
        self.source = source
        self.name = name

    def __call__(self, method, path, token, data=None, params=None):
        assert token == "fake-token"
        self.calls.append((method, path, data, params))
        if method == "GET" and path == f"/project_templates/{TEMPLATE}":
            assert params == {"opt_fields": "name,team.gid,team.organization.gid"}
            return {"data": {"name": "Blueprint", "team": {"gid": TEAM, "organization": {"gid": "1200000000000099"}}}}
        if method == "GET" and path.startswith("/teams/") and not path.endswith("/projects"):
            assert params == {"opt_fields": "organization.gid"}
            return {"data": {"organization": {"gid": "1200000000000088"}}}
        if method == "GET" and path.endswith("/projects"):
            assert params["archived"] in ("true", "false")
            if not params.get("offset"):
                return {"data": [{"gid": "other", "name": "Other"}],
                        "next_page": {"offset": "page_b"}}
            rows = ([{"gid": PROJECT, "name": NAME}]
                    if self.duplicate and params["archived"] == "true" else [])
            return {"data": rows, "next_page": None}
        if method == "GET" and path.endswith("/typeahead"):
            assert params["resource_type"] == "project" and params["query"] == NAME
            rows = [{"gid": "teamless", "name": NAME}] if self.teamless_duplicate else []
            return {"data": [{"gid": "near", "name": NAME + " (old)"}] + rows}
        if method == "POST" and path == f"/project_templates/{TEMPLATE}/instantiateProject":
            return {"data": {"gid": JOB}}
        if method == "GET" and path == f"/jobs/{JOB}":
            assert params == {"opt_fields": "status,new_project.gid"}
            status = self.statuses[0]
            if len(self.statuses) > 1:
                self.statuses.pop(0)
            return {"data": {"status": status, "new_project": {"gid": PROJECT}}}
        if method == "GET" and path == f"/projects/{PROJECT}":
            assert params == {"opt_fields": "name,created_from_template.gid"}
            return {"data": {"name": self.name, "created_from_template": {"gid": self.source}}}
        raise AssertionError(f"unexpected request: {method} {path}")

    def posts(self):
        return [c for c in self.calls if c[0] == "POST"]


@pytest.fixture
def setup(monkeypatch):
    def install(fake):
        token_calls = []
        monkeypatch.setattr(_asana, "fetch_token", lambda **kw: token_calls.append(kw) or "fake-token")
        monkeypatch.setattr(_asana, "request", fake)
        clock = {"now": 0, "sleeps": []}
        def sleep(seconds):
            clock["sleeps"].append(seconds)
            clock["now"] += seconds
        monkeypatch.setattr(create.time, "monotonic", lambda: clock["now"])
        monkeypatch.setattr(create.time, "sleep", sleep)
        return clock, token_calls
    return install


def test_archived_duplicate_refused_after_pagination(setup, capsys):
    fake = FakeAsana(duplicate=True)
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        create.main(ARGS)
    assert exc.value.code == 3
    assert capsys.readouterr().out.strip() == f"EXISTS {NAME} https://app.asana.com/0/{PROJECT}/list"
    assert fake.posts() == []
    pages = [c[3] for c in fake.calls if c[1].endswith("/projects")]
    assert [(p["archived"], p.get("offset")) for p in pages] == [
        ("false", None), ("false", "page_b"), ("true", None), ("true", "page_b")]


def test_teamless_duplicate_found_by_workspace_search(setup, capsys):
    fake = FakeAsana(teamless_duplicate=True)
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        create.main(ARGS)
    assert exc.value.code == 3
    assert capsys.readouterr().out.strip() == f"EXISTS {NAME} https://app.asana.com/0/teamless/list"
    assert fake.posts() == []


def test_success_polls_then_checks_nested_template(setup, capsys):
    fake = FakeAsana()
    clock, tokens = setup(fake)
    create.main(ARGS)
    assert tokens == [{}]
    assert clock["sleeps"] == [2]
    assert fake.posts() == [("POST", f"/project_templates/{TEMPLATE}/instantiateProject",
                            {"data": {"name": NAME, "team": TEAM, "public": False}}, None)]
    assert fake.calls[-1][1] == f"/projects/{PROJECT}"
    assert capsys.readouterr().out.strip() == f"CREATED {NAME} https://app.asana.com/0/{PROJECT}/list"


def test_timeout_is_unknown_with_only_one_post(setup, capsys):
    fake = FakeAsana(statuses=["in_progress"])
    clock, _ = setup(fake)
    with pytest.raises(SystemExit) as exc:
        create.main(ARGS)
    assert exc.value.code == 4
    assert clock["now"] == 60 and set(clock["sleeps"]) == {2}
    assert len(fake.posts()) == 1
    assert capsys.readouterr().out.strip() == (
        f"UNKNOWN: job {JOB} still running; check the team's projects before running again")


@pytest.mark.parametrize("source,name,difference", [
    ("wrong_template", NAME, "created_from_template.gid"), (TEMPLATE, "Wrong name", "name")])
def test_readback_mismatch_fails(setup, capsys, source, name, difference):
    fake = FakeAsana(source=source, name=name)
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        create.main(ARGS)
    assert exc.value.code == 1
    out = capsys.readouterr().out
    assert "FAILED" in out and difference in out and "CREATED" not in out
    assert len(fake.posts()) == 1


def test_dry_run_reads_duplicate_check_but_never_posts(setup, capsys):
    fake = FakeAsana()
    setup(fake)
    create.main([*ARGS, "--dry-run"])
    out = capsys.readouterr().out
    assert json.loads(out[out.index("{"):]) == {"data": {"name": NAME, "team": TEAM, "public": False}}
    assert fake.posts() == []
    assert len(fake.calls) == 6  # template, typeahead, four team-project pages


def test_explicit_team_and_token_secret(setup, monkeypatch):
    monkeypatch.setattr(_asana, "WORKSPACE", "")
    fake = FakeAsana()
    _, tokens = setup(fake)
    create.main([*ARGS, "--team", "1200000000000005", "--token-secret", "asana-example", "--token-project", "example-secrets"])
    assert tokens == [{"secret_name": "asana-example", "project": "example-secrets"}]
    assert fake.posts()[0][2]["data"]["team"] == "1200000000000005"
    assert all(c[1] == "/teams/1200000000000005/projects" for c in fake.calls if c[1].endswith("/projects"))
    typeaheads = [c[1] for c in fake.calls if c[1].endswith("/typeahead")]
    assert typeaheads == ["/workspaces/1200000000000088/typeahead"]


def test_failed_job_exits_without_readback_or_retry(setup, capsys):
    fake = FakeAsana(statuses=["failed"])
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        create.main(ARGS)
    assert exc.value.code == 1
    assert "FAILED" in capsys.readouterr().out
    assert len(fake.posts()) == 1
    assert not any(c[1] == f"/projects/{PROJECT}" for c in fake.calls)


def test_draft_first_config_blocks_a_live_create_without_approved(setup, monkeypatch):
    """write_defaults.post_mode draft-first: a live create needs --approved; nothing is posted."""
    import _defaults
    d, problem = _defaults.parse({"post_mode": "draft-first"})
    monkeypatch.setattr(_asana, "WRITE_DEFAULTS", d)
    monkeypatch.setattr(_asana, "WRITE_DEFAULTS_PROBLEM", problem)
    fake = FakeAsana()
    setup(fake)
    with pytest.raises(SystemExit) as exc:
        create.main(ARGS)
    assert "draft-first" in str(exc.value)
    assert fake.posts() == []
    create.main(ARGS + ["--approved"])
    assert len(fake.posts()) == 1
