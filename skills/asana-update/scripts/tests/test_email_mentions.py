"""Email mentions: an anchor with data-asana-email becomes a gid before any write. Fakes only."""
import sys

import pytest

import _asana
import edit_comment as ec
import post_comment as pc
import update_task as ut

USERS = {"alice@example.com": "111", "bob@example.com": "222"}
GID = "1210000000000003"
BODY = '<a data-asana-email="alice@example.com"/> please look.'


def fake_users(monkeypatch):
    lookups = []

    def fake_paginate(path, token, params=None):
        lookups.append(path)
        return [{"gid": g, "email": e} for e, g in USERS.items()]

    monkeypatch.setattr(_asana, "paginate", fake_paginate)
    return lookups


def test_resolves_one_email(monkeypatch):
    fake_users(monkeypatch)
    out = _asana.resolve_email_mentions('<a data-asana-email="alice@example.com"/> hi', "T")
    assert out == '<a data-asana-gid="111"/> hi'


def test_several_emails_one_lookup_per_distinct(monkeypatch):
    lookups = fake_users(monkeypatch)
    html = ('<a data-asana-email="alice@example.com"/> <a data-asana-email="bob@example.com"/> '
            '<a data-asana-email="ALICE@example.com"/>')
    out = _asana.resolve_email_mentions(html, "T")
    assert out == '<a data-asana-gid="111"/> <a data-asana-gid="222"/> <a data-asana-gid="111"/>'
    assert len(lookups) == 2


@pytest.mark.parametrize("tag", [
    "<a data-asana-email='alice@example.com'/>",
    '<a   DATA-ASANA-EMAIL = "alice@example.com" />',
    '<A data-asana-email="Alice@Example.com"/>',
])
def test_quote_space_and_case_variants(monkeypatch, tag):
    fake_users(monkeypatch)
    assert _asana.resolve_email_mentions(tag, "T") == '<a data-asana-gid="111"/>'


def test_text_outside_tags_untouched(monkeypatch):
    fake_users(monkeypatch)
    html = 'a@b.c <strong>x</strong>\n  <a href="http://x">l</a> ok'
    assert _asana.resolve_email_mentions(html, "T") == html


def test_unknown_email_raises_naming_it(monkeypatch):
    fake_users(monkeypatch)
    with pytest.raises(ValueError, match="nobody@example.com"):
        _asana.resolve_email_mentions('<a data-asana-email="nobody@example.com"/>', "T")


@pytest.mark.parametrize("tag", [
    '<a data-asana-email=""/>', '<a data-asana-email="not-an-email"/>',
    "<a data-asana-email=alice@example.com/>",
])
def test_malformed_tag_raises(monkeypatch, tag):
    fake_users(monkeypatch)
    with pytest.raises(ValueError, match="malformed"):
        _asana.resolve_email_mentions(tag, "T")


def _post(monkeypatch, tmp_path, body, argv=()):
    calls = []

    def fake_request(method, path, token, data=None, params=None):
        calls.append((method, path, data))
        if method == "POST" and path.endswith("/stories"):
            return {"data": {"gid": "555"}}
        if path == "/stories/555":
            return {"data": {"html_text": '<body><a data-asana-gid="111" '
                                          'data-asana-type="user">@Ken</a></body>'}}
        if params and "followers" in params.get("opt_fields", ""):
            return {"data": {"followers": [{"gid": "111", "name": "Ken"}]}}
        return {"data": {"name": "T"}}

    f = tmp_path / "b.html"
    f.write_text(body)
    monkeypatch.setattr(pc, "request", fake_request)
    monkeypatch.setattr(pc, "fetch_token", lambda *a, **k: "TOK")
    monkeypatch.setattr(sys, "argv", ["post_comment.py", GID, "--html-file", str(f), *argv])
    pc.main()
    return calls


def test_post_unknown_email_sees_no_write(monkeypatch, tmp_path):
    fake_users(monkeypatch)
    seen = []
    monkeypatch.setattr(pc, "request", lambda *a, **k: seen.append(a) or {"data": {}})
    f = tmp_path / "b.html"
    f.write_text('<a data-asana-email="x@example.invalid"/> hi')
    monkeypatch.setattr(pc, "fetch_token", lambda *a, **k: "TOK")
    monkeypatch.setattr(sys, "argv", ["post_comment.py", GID, "--html-file", str(f)])
    with pytest.raises(SystemExit) as e:
        pc.main()
    assert "nothing posted" in str(e.value) and "x@example.invalid" in str(e.value)
    assert seen == []


def test_post_dry_run_prints_mention_lines(monkeypatch, tmp_path, capsys):
    fake_users(monkeypatch)
    calls = _post(monkeypatch, tmp_path, BODY, ["--dry-run"])
    out = capsys.readouterr().out
    assert "Mention: alice@example.com -> 111" in out
    assert "TOK" not in out
    assert 'data-asana-gid=\\"111\\"' in out
    assert not any(m == "POST" for m, *_ in calls)


def test_post_dry_run_without_token_says_resolved_at_send(monkeypatch, tmp_path, capsys):
    fake_users(monkeypatch)

    def no_token(*a, **k):
        raise OSError("no gcloud")

    f = tmp_path / "b.html"
    f.write_text(BODY)
    monkeypatch.setattr(pc, "fetch_token", no_token)
    monkeypatch.setattr(pc, "request", lambda *a, **k: pytest.fail("no call expected"))
    monkeypatch.setattr(sys, "argv", ["post_comment.py", GID, "--html-file", str(f), "--dry-run"])
    pc.main()
    assert "Mention: alice@example.com -> (resolved at send)" in capsys.readouterr().out


def test_follower_step_receives_resolved_gid(monkeypatch, tmp_path):
    fake_users(monkeypatch)
    calls = _post(monkeypatch, tmp_path, BODY)
    posted = next(d for m, p, d in calls if m == "POST" and p.endswith("/stories"))
    assert '<a data-asana-gid="111"/>' in posted["data"]["html_text"]
    assert "data-asana-email" not in posted["data"]["html_text"]
    follow = next(d for m, p, d in calls if p.endswith("/addFollowers"))
    assert follow == {"data": {"followers": ["111"]}}


def test_edit_dry_run_resolves(monkeypatch, tmp_path, capsys):
    fake_users(monkeypatch)

    def fake_request(method, path, token, data=None, params=None):
        assert method == "GET"
        if path.startswith("/stories/"):
            return {"data": {"resource_subtype": "comment_added", "created_by": {"gid": "9"},
                             "target": {"gid": GID, "name": "T"}, "html_text": "old"}}
        return {"data": {"gid": "9", "name": "Me"}}

    f = tmp_path / "b.html"
    f.write_text(BODY)
    monkeypatch.setattr(ec, "request", fake_request)
    monkeypatch.setattr(ec, "fetch_token", lambda *a, **k: "TOK")
    ec.main(["555", "--html-file", str(f), "--dry-run"])
    out = capsys.readouterr().out
    assert "Mention: alice@example.com -> 111" in out
    assert "Will add as followers (after the edit, users only): 111" in out


def test_assignee_email_resolves(monkeypatch, capsys):
    fake_users(monkeypatch)
    monkeypatch.setattr(ut, "fetch_token", lambda *a, **k: "TOK")
    monkeypatch.setattr(sys, "argv",
                        ["update_task.py", "1", "--assignee", "alice@example.com", "--dry-run"])
    ut.main()
    out = capsys.readouterr().out
    assert "Assignee: alice@example.com -> 111" in out
    assert '"assignee": "111"' in out


def test_assignee_unknown_email_writes_nothing(monkeypatch):
    fake_users(monkeypatch)
    monkeypatch.setattr(ut, "fetch_token", lambda *a, **k: "TOK")
    monkeypatch.setattr(ut, "request", lambda *a, **k: pytest.fail("write"))
    monkeypatch.setattr(sys, "argv", ["update_task.py", "1", "--assignee", "no@example.invalid"])
    with pytest.raises(SystemExit) as e:
        ut.main()
    assert "nothing written" in str(e.value)


# --- review fixes: workspace, fail-closed wrap_body, lookup errors ---

def _raising(*a, **k):
    raise OSError("x")


def test_no_email_tag_never_calls_paginate(monkeypatch):
    monkeypatch.setattr(_asana, "paginate", lambda *a, **k: pytest.fail("lookup"))
    html = '<a data-asana-gid="111"/> hi'
    assert _asana.resolve_email_mentions(html, "T") == html


def test_wrap_body_refuses_unresolved_email_tag():
    with pytest.raises(ValueError, match="unresolved"):
        _asana.wrap_body(BODY)


def test_lookup_http_error_becomes_refusal(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("HTTP 500 secret-body-text")

    monkeypatch.setattr(_asana, "paginate", boom)
    with pytest.raises(ValueError) as e:
        _asana.resolve_email_mentions(BODY, "TOKSECRET")
    assert "alice@example.com" in str(e.value)
    assert "secret-body-text" not in str(e.value) and "TOKSECRET" not in str(e.value)


def _post_argv(monkeypatch, tmp_path, body, *extra):
    f = tmp_path / "b.html"
    f.write_text(body)
    monkeypatch.setattr(pc, "fetch_token", lambda *a, **k: "TOK")
    monkeypatch.setattr(sys, "argv", ["post_comment.py", GID, "--html-file", str(f), *extra])


def test_post_lookup_error_prints_nothing_posted(monkeypatch, tmp_path):
    monkeypatch.setattr(_asana, "paginate", _raising)
    monkeypatch.setattr(pc, "request", lambda *a, **k: pytest.fail("write"))
    _post_argv(monkeypatch, tmp_path, BODY)
    with pytest.raises(SystemExit) as e:
        pc.main()
    assert "nothing posted" in str(e.value) and "alice@example.com" in str(e.value)


def test_post_dry_run_lookup_error_says_resolved_at_send(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(_asana, "paginate", _raising)
    monkeypatch.setattr(pc, "request", lambda *a, **k: pytest.fail("call"))
    _post_argv(monkeypatch, tmp_path, BODY, "--dry-run")
    pc.main()
    assert "Mention: alice@example.com -> (resolved at send)" in capsys.readouterr().out


def test_post_malformed_tag_refuses(monkeypatch, tmp_path):
    fake_users(monkeypatch)
    monkeypatch.setattr(pc, "request", lambda *a, **k: pytest.fail("write"))
    _post_argv(monkeypatch, tmp_path, '<a data-asana-email="nope"/> hi')
    with pytest.raises(SystemExit) as e:
        pc.main()
    assert "malformed" in str(e.value)


def test_edit_live_unknown_email_makes_no_put(monkeypatch, tmp_path):
    fake_users(monkeypatch)
    methods = []

    def fake_request(method, path, token, data=None, params=None):
        methods.append(method)
        return {"data": {"resource_subtype": "comment_added", "created_by": {"gid": "9"},
                         "gid": "9", "target": {"gid": GID}}}

    f = tmp_path / "b.html"
    f.write_text('<a data-asana-email="who@example.com"/> hi')
    monkeypatch.setattr(ec, "request", fake_request)
    monkeypatch.setattr(ec, "fetch_token", lambda *a, **k: "TOK")
    with pytest.raises(SystemExit) as e:
        ec.main(["555", "--html-file", str(f)])
    assert "nothing edited" in str(e.value) and "who@example.com" in str(e.value)
    assert "PUT" not in methods


def test_configured_workspace_reaches_the_lookup(monkeypatch, tmp_path):
    seen = []

    def fake_paginate(path, token, params=None):
        seen.append(path)
        return [{"gid": "111", "email": "alice@example.com"}]

    monkeypatch.setattr(_asana, "paginate", fake_paginate)
    monkeypatch.setattr(pc, "WORKSPACE", "999")
    _post(monkeypatch, tmp_path, BODY, ["--dry-run"])
    assert seen == ["/workspaces/999/users"]


def test_assignee_dry_run_token_failure_goes_on(monkeypatch, capsys):
    monkeypatch.setattr(ut, "fetch_token", _raising)
    monkeypatch.setattr(sys, "argv",
                        ["update_task.py", "1", "--assignee", "alice@example.com", "--dry-run"])
    ut.main()
    assert "Assignee: alice@example.com -> (resolved at send)" in capsys.readouterr().out


# --- round 2 ---

def test_open_anchor_form_is_malformed(monkeypatch):
    fake_users(monkeypatch)
    with pytest.raises(ValueError, match="malformed"):
        _asana.resolve_email_mentions('<a data-asana-email="alice@example.com">Alice</a>', "T")


def test_append_description_refuses_email_tag(monkeypatch, tmp_path):
    import append_description as ad
    f = tmp_path / "d.html"
    f.write_text(BODY)
    monkeypatch.setattr(ad, "fetch_token", lambda *a, **k: pytest.fail("token"))
    monkeypatch.setattr(ad, "request", lambda *a, **k: pytest.fail("call"))
    monkeypatch.setattr(sys, "argv", ["append_description.py", GID, "--html-file", str(f)])
    with pytest.raises(SystemExit) as e:
        ad.main()
    assert "unresolved" in str(e.value)


def test_create_task_plain_html_notes_refuse_email_tag(tmp_path):
    from types import SimpleNamespace
    import create_task
    f = tmp_path / "n.html"
    f.write_text(BODY)
    args = SimpleNamespace(name="X", assignee=None, notes=None, notes_file=None,
                           html_notes_file=str(f), due=None, parent=None, project="p")
    with pytest.raises(SystemExit):
        create_task.build_payload(args)


def test_assignee_dry_run_unknown_user(monkeypatch, capsys):
    fake_users(monkeypatch)
    monkeypatch.setattr(ut, "fetch_token", lambda *a, **k: "TOK")
    monkeypatch.setattr(sys, "argv",
                        ["update_task.py", "1", "--assignee", "zed@example.com", "--dry-run"])
    ut.main()
    assert "Assignee: zed@example.com -> UNKNOWN (live run refuses)" in capsys.readouterr().out


def test_dry_run_without_token_lists_planned_followers(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(pc, "request", lambda *a, **k: pytest.fail("call"))
    monkeypatch.setattr(pc, "fetch_token", _raising)
    f = tmp_path / "b.html"
    f.write_text(BODY)
    monkeypatch.setattr(sys, "argv", ["post_comment.py", GID, "--html-file", str(f), "--dry-run"])
    pc.main()
    assert ("Will add as followers (by email, resolved at send): alice@example.com"
            in capsys.readouterr().out)
