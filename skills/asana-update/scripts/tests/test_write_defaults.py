"""A person's write defaults (config block `write_defaults`).

The load-bearing proof here: a caller with no setting behaves
exactly as before. Callers with no write_defaults config pass no new flag,
so what must hold is: no block, an empty block, and the config template's own block all
parse to the empty result; the empty result never stops, warns or blocks anything.
"""
import importlib
import json
import sys

import pytest

import _asana
import _defaults
import append_description
import create_task
import edit_comment
import post_comment
import replace_in_description
import update_task

GID = "1210000000000003"
DRAFT_FIRST = {"post_mode": "draft-first"}


def parsed(raw):
    d, problem = _defaults.parse(raw)
    assert problem is None, problem
    return d


@pytest.fixture
def defaults(monkeypatch):
    def set_block(raw):
        d, problem = _defaults.parse(raw)
        monkeypatch.setattr(_asana, "WRITE_DEFAULTS", d)
        monkeypatch.setattr(_asana, "WRITE_DEFAULTS_PROBLEM", problem)
    return set_block


# ---- no setting means no change (the unattended-agent proof) -------------------------

TEMPLATE_BLOCK = {
    "post_mode": "",
    "max_summary_chars": 0,
    "tag_never": [],
    "tag_always": [],
    "save_place": {"asana_project_gid": ""},
}

UNATTENDED_CONFIGS = [
    None,
    {},
    {"post_mode": ""},
    TEMPLATE_BLOCK,
    {"post_mode": None, "max_summary_chars": None, "tag_never": None, "save_place": None},
]


@pytest.mark.parametrize("raw", UNATTENDED_CONFIGS)
def test_no_setting_parses_to_the_empty_result(raw):
    d, problem = _defaults.parse(raw)
    assert problem is None
    assert d == _defaults.EMPTY and _defaults.is_default(d)


@pytest.mark.parametrize("raw", UNATTENDED_CONFIGS)
@pytest.mark.parametrize("approved", [False, True])
@pytest.mark.parametrize("dry_run", [False, True])
def test_no_setting_never_stops_a_write(raw, approved, dry_run):
    d, problem = _defaults.parse(raw)
    assert _defaults.gate_message(d, problem, approved, dry_run) is None
    assert _defaults.tag_problems(d, ["a@example.com"], ["123"]) == ([], [])


def test_empty_result_adds_nothing_to_the_shape_check():
    body = "<b>hi</b>"
    assert _asana.shape_problems(body) == _asana.shape_problems(body, summary_limit=0)
    long_summary = "x" * 450 + "<hr>detail"
    assert _asana.shape_problems(long_summary) == _asana.shape_problems(long_summary, summary_limit=0)


@pytest.mark.parametrize("raw", UNATTENDED_CONFIGS)
def test_a_config_file_without_a_setting_loads_as_default(raw, tmp_path, monkeypatch):
    """The real import path: a config with no write_defaults, or an empty block, gives the empty result."""
    cfg = {"user_email": "agent@example.com", "gcp_project": "agent-x",
           "token_secret": "asana-service-token", "agent_user_gids": ["1"]}
    if raw is not None:
        cfg["write_defaults"] = raw
    cfg_file = tmp_path / "asana-update.config.json"
    cfg_file.write_text(json.dumps(cfg))
    monkeypatch.setenv("ASANA_UPDATE_CONFIG", str(cfg_file))
    try:
        reloaded = importlib.reload(_asana)
        assert reloaded.WRITE_DEFAULTS == _defaults.EMPTY
        assert reloaded.WRITE_DEFAULTS_PROBLEM is None
    finally:
        monkeypatch.delenv("ASANA_UPDATE_CONFIG", raising=False)
        importlib.reload(_asana)


def test_template_block_matches_the_tests_idea_of_default():
    path = _asana.os.path.join(_asana.os.path.dirname(_asana.os.path.dirname(_asana.os.path.dirname(
        _asana.os.path.abspath(__file__)))), "templates", "asana-update.config.example.json")
    with open(path, encoding="utf-8") as f:
        assert json.load(f)["write_defaults"] == {}


# ---- parsing a real setting ----------------------------------------------------------

def test_a_real_setting_parses():
    d = parsed({"post_mode": " Draft-First ", "max_summary_chars": 300,
                "tag_never": ["Boss@Example.com"], "tag_always": ["123"],
                "save_place": {"asana_project_gid": " 999 "}})
    assert d == {"post_mode": "draft-first", "max_summary_chars": 300,
                 "tag_never": ["boss@example.com"], "tag_always": ["123"],
                 "save_place_project": "999"}


@pytest.mark.parametrize("raw", [
    "draft-first", ["x"], {"post_mode": "draft"}, {"post_mode": 1},
    {"max_summary_chars": -1}, {"max_summary_chars": "300"}, {"max_summary_chars": True},
    {"tag_never": "a@example.com"}, {"tag_always": [1]}, {"save_place": "123"}, {"save_place": {"asana_project_gid": 5}},
])
def test_a_bad_block_is_a_named_problem_and_stops_live_writes(raw):
    d, problem = _defaults.parse(raw)
    assert problem and "write_defaults" in problem
    assert d == _defaults.EMPTY
    assert "nothing written" in _defaults.gate_message(d, problem, True, False)
    assert _defaults.gate_message(d, problem, True, True) is None  # a dry run still shows the draft


# ---- draft-first --------------------------------------------------------------------

def test_draft_first_stops_a_live_write_until_approved():
    d = parsed(DRAFT_FIRST)
    assert "draft-first" in _defaults.gate_message(d, None, False, False)
    assert _defaults.gate_message(d, None, True, False) is None
    assert _defaults.gate_message(d, None, False, True) is None


def test_post_mode_post_never_stops():
    assert _defaults.gate_message(parsed({"post_mode": "post"}), None, False, False) is None


class Reached(Exception):
    pass


def _fake(writes):
    def fake_request(method, path, token, data=None, params=None):
        if method in ("POST", "PUT", "DELETE"):
            writes.append((method, path))
            raise Reached
        if path.startswith("/stories/"):
            return {"data": {"resource_subtype": "comment_added", "created_by": {"gid": "1"},
                             "target": {"gid": GID}, "html_text": "<body>old</body>"}}
        if path == "/users/me":
            return {"data": {"gid": "1", "name": "Me"}}
        return {"data": {"name": "T", "html_notes": "<body>a</body>"}}
    return fake_request


def _patch(monkeypatch, mod, writes):
    monkeypatch.setattr(mod, "request", _fake(writes), raising=False)
    monkeypatch.setattr(_asana, "request", _fake(writes))
    monkeypatch.setattr(mod, "fetch_token", lambda *a, **k: "TOK", raising=False)
    monkeypatch.setattr(_asana, "fetch_token", lambda *a, **k: "TOK")


def _html(tmp_path):
    f = tmp_path / "b.html"
    f.write_text("hello")
    return str(f)


def _cases(tmp_path):
    return [
        (post_comment, ["post_comment.py", GID, "--text", "hi"]),
        (update_task, ["update_task.py", GID, "--complete"]),
        (append_description, ["append_description.py", GID, "--html-file", _html(tmp_path)]),
        (replace_in_description, ["replace_in_description.py", GID, "--old", "a", "--new", "b"]),
        (edit_comment, ["edit_comment.py", "123", "--text", "hi"]),
    ]


@pytest.mark.parametrize("index", range(5))
def test_every_text_write_script_obeys_the_gate_and_the_approval(index, tmp_path, monkeypatch, defaults):
    mod, argv = _cases(tmp_path)[index]
    # No setting: reaches the write (unchanged behaviour).
    defaults(None)
    writes = []
    _patch(monkeypatch, mod, writes)
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(Reached):
        mod.main()
    assert len(writes) == 1
    # draft-first, not approved: stops with the message, before any write.
    defaults(DRAFT_FIRST)
    writes.clear()
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as exc:
        mod.main()
    assert "draft-first" in str(exc.value) and writes == []
    # draft-first, approved: reaches the write.
    monkeypatch.setattr(sys, "argv", argv + ["--approved"])
    with pytest.raises(Reached):
        mod.main()
    assert len(writes) == 1
    # draft-first, dry run: shows the draft, writes nothing.
    monkeypatch.setattr(sys, "argv", argv + ["--dry-run"])
    writes.clear()
    try:
        mod.main()
    except (SystemExit, Reached):
        pass
    assert writes == []


def test_create_task_obeys_the_gate(monkeypatch, defaults):
    defaults(DRAFT_FIRST)
    calls = []
    monkeypatch.setattr(_asana, "request", lambda *a, **k: calls.append(a) or {"data": {}})
    monkeypatch.setattr(_asana, "fetch_token", lambda *a, **k: calls.append("token") or "TOK")
    monkeypatch.setattr(sys, "argv", ["create_task.py", "--project", "1", "--name", "N"])
    with pytest.raises(SystemExit) as exc:
        create_task.main()
    assert "draft-first" in str(exc.value) and calls == []


def test_create_task_dry_run_is_not_gated(monkeypatch, capsys, defaults):
    defaults(DRAFT_FIRST)
    monkeypatch.setattr(sys, "argv", ["create_task.py", "--project", "1", "--name", "N", "--dry-run"])
    create_task.main()
    assert '"name": "N"' in capsys.readouterr().out


def test_every_gated_script_takes_approved():
    import argparse
    for mod in (post_comment, update_task, append_description, replace_in_description, edit_comment):
        src = open(mod.__file__).read()
        assert "add_approved_arg" in src and "write_gate" in src, mod.__name__
    p = argparse.ArgumentParser()
    _asana.add_approved_arg(p)
    assert p.parse_args(["--approved"]).approved is True and p.parse_args([]).approved is False


# ---- wording length -----------------------------------------------------------------

def test_summary_limit_blocks_a_long_summary_only_when_set():
    body = "x" * 120 + "<hr>" + "d" * 300
    assert _asana.shape_problems(body, summary_limit=100)[0]
    assert not _asana.shape_problems(body, summary_limit=150)[0]
    assert not _asana.shape_problems(body)[0]


def test_summary_limit_counts_the_whole_body_when_there_is_no_hr():
    assert _asana.shape_problems("y" * 200, summary_limit=100)[0]
    assert _asana.shape_problems("y" * 200, is_html=False, summary_limit=100)[0]
    assert not _asana.shape_problems("y" * 90, summary_limit=100)[0]


def test_post_comment_refuses_a_long_summary_when_the_person_set_a_limit(tmp_path, monkeypatch, defaults, capsys):
    defaults({"max_summary_chars": 50})
    _patch(monkeypatch, post_comment, [])
    monkeypatch.setattr(sys, "argv", ["post_comment.py", GID, "--text", "z" * 80])
    with pytest.raises(SystemExit) as exc:
        post_comment.main()
    assert "max_summary_chars" in str(exc.value)


# ---- tag rules ----------------------------------------------------------------------

def test_tag_never_blocks_and_tag_always_warns():
    d = parsed({"tag_never": ["boss@example.com", "777"], "tag_always": ["me@example.com"]})
    blocking, warnings = _defaults.tag_problems(d, ["Boss@Example.com"], ["123"])
    assert len(blocking) == 1 and "boss@example.com" in blocking[0]
    assert warnings == ["you usually tag me@example.com (tag_always) and this does not"]
    blocking, warnings = _defaults.tag_problems(d, ["me@example.com"], ["777"])
    assert len(blocking) == 1 and "777" in blocking[0] and warnings == []


def test_post_comment_blocks_a_never_tagged_person(tmp_path, monkeypatch, defaults):
    defaults({"tag_never": ["boss@example.com"]})
    f = tmp_path / "c.html"
    f.write_text('<a data-asana-gid="42"/> hi')
    _patch(monkeypatch, post_comment, [])
    monkeypatch.setattr(post_comment, "resolve_mentions_in_body", lambda html, *a, **k: (html, None))
    defaults({"tag_never": ["42"]})
    monkeypatch.setattr(sys, "argv", ["post_comment.py", GID, "--html-file", str(f)])
    with pytest.raises(SystemExit) as exc:
        post_comment.main()
    assert "tag_never" in str(exc.value)


# ---- target check and save place ----------------------------------------------------

def test_target_check_names_task_account_assignee_and_tags(monkeypatch):
    def fake(method, path, token, data=None, params=None):
        return {"data": {"name": "Plan", "completed": False, "assignee": {"name": "Sam"},
                         "parent": {"name": "Big"}, "workspace": {"name": "Acme"},
                         "memberships": [{"project": {"name": "Sprint"}, "section": {"name": "Building"}}]}}
    monkeypatch.setattr(_asana, "request", fake)
    text = "\n".join(_asana.target_check_lines(GID, "TOK", ["a@example.com"]))
    for part in ("Plan", "subtask of \"Big\"", "Acme", "Sprint > Building", "assignee Sam", "tagging a@example.com"):
        assert part in text


def test_target_check_never_raises(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr(_asana, "request", boom)
    assert "could not read" in _asana.target_check_lines(GID, "TOK")[0]


def test_dry_run_prints_the_target_check_only_in_draft_first(monkeypatch, capsys, defaults):
    def fake(method, path, token, data=None, params=None):
        return {"data": {"name": "Plan", "workspace": {"name": "W"}, "memberships": []}}
    for mode, expect in ((DRAFT_FIRST, True), (None, False)):
        defaults(mode)
        monkeypatch.setattr(_asana, "request", fake)
        monkeypatch.setattr(post_comment, "fetch_token", lambda *a, **k: "TOK")
        monkeypatch.setattr(sys, "argv", ["post_comment.py", GID, "--text", "hi", "--dry-run"])
        post_comment.main()
        assert ("Target check:" in capsys.readouterr().out) is expect


def test_save_place_fills_a_missing_project_only(monkeypatch, defaults, capsys):
    defaults({"save_place": {"asana_project_gid": "555"}})
    args = create_task.parse_args(["--name", "N", "--dry-run"])
    assert args.project == "555"
    assert "default save place" in capsys.readouterr().err
    args = create_task.parse_args(["--name", "N", "--project", "9", "--dry-run"])
    assert args.project == "9"
    args = create_task.parse_args(["--name", "N", "--parent", "8", "--dry-run"])
    assert args.project is None


def test_without_a_save_place_create_still_needs_a_project(defaults):
    defaults(None)
    with pytest.raises(SystemExit):
        create_task.parse_args(["--name", "N", "--dry-run"])


# ---- review round 1 (Codex + Fable, 2026-11-20) --------------------------------------

import glob  # noqa: E402
import importlib.util  # noqa: E402
import os  # noqa: E402

NOT_GATED = {"stage_update.py", "apply_batch.py"}  # build-stage carve-out; plan-then-approve


def test_every_live_write_script_is_gated_except_the_two_named():
    """A script with a POST, PUT or DELETE to Asana must carry the gate, or be one of two
    documented exceptions. New write scripts fail here until they take the gate."""
    scripts_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    missing = []
    for path in sorted(glob.glob(os.path.join(scripts_dir, "*.py"))):
        name = os.path.basename(path)
        if name.startswith("_") or name in NOT_GATED:
            continue
        src = open(path, encoding="utf-8").read()
        writes = any(f'"{verb}"' in src for verb in ("POST", "PUT", "DELETE"))
        if writes and not ("write_gate(args)" in src and "add_approved_arg" in src):
            missing.append(name)
    assert missing == []


def test_delete_comment_and_log_time_obey_the_gate(tmp_path, monkeypatch, defaults):
    import delete_comment
    import log_time
    for mod, argv in ((delete_comment, ["delete_comment.py", "123"]),
                      (log_time, ["log_time.py", GID, "--minutes", "5", "--date", "2026-11-20"])):
        defaults(DRAFT_FIRST)
        writes = []
        _patch(monkeypatch, mod, writes)
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(SystemExit) as exc:
            mod.main()
        assert "draft-first" in str(exc.value) and writes == []


def test_asana_loads_by_path_without_the_scripts_folder_on_sys_path(monkeypatch):
    """Callers that load _asana.py with spec_from_file_location and
    never add this folder to sys.path: a plain `import _defaults` broke them."""
    scripts_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    monkeypatch.setattr(sys, "path", [p for p in sys.path if os.path.abspath(p or ".") != scripts_dir])
    monkeypatch.delitem(sys.modules, "_defaults", raising=False)
    spec = importlib.util.spec_from_file_location("path_loaded_asana", os.path.join(scripts_dir, "_asana.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.WRITE_DEFAULTS is not None and mod.WRITE_DEFAULTS_PROBLEM is None
    assert mod._defaults.EMPTY == _defaults.EMPTY


def test_a_literal_hr_in_plain_text_does_not_hide_a_long_body():
    assert _asana.shape_problems("OK<hr>" + "x" * 154, is_html=False, summary_limit=10)[0]


def test_tag_rule_written_as_an_email_matches_a_mention_by_gid():
    d = parsed({"tag_never": ["boss@example.com"], "tag_always": ["me@example.com"]})
    blocking, warnings = _defaults.tag_problems(d, [], ["42"], {"boss@example.com": "42", "me@example.com": "7"})
    assert len(blocking) == 1 and len(warnings) == 1
    blocking, warnings = _defaults.tag_problems(d, [], ["7"], {"boss@example.com": "42", "me@example.com": "7"})
    assert blocking == [] and warnings == []
    # a rule written as a gid matches a mention written as an email
    d = parsed({"tag_never": ["42"]})
    assert _defaults.tag_problems(d, ["boss@example.com"], [], {"boss@example.com": "42"})[0]


def test_tag_check_makes_no_call_without_rules(defaults):
    defaults({"post_mode": "draft-first"})

    def no_token():
        raise AssertionError("token read with no tag rules")
    assert _asana.tag_check(["a@example.com"], ["1"], no_token) == ([], [])


def test_tag_check_resolves_emails_for_the_comparison(monkeypatch, defaults):
    defaults({"tag_never": ["boss@example.com"]})
    monkeypatch.setattr(_asana, "resolve_user_gid", lambda email, token, ws=None: "42")
    blocking, _ = _asana.tag_check([], ["42"], lambda: "TOK")
    assert blocking
    # a token that cannot be read falls back to literal matching, never an error
    def bad():
        raise SystemExit("no token")
    assert _asana.tag_check([], ["42"], bad) == ([], [])


def test_target_check_names_the_posting_account_and_every_tagged_person(monkeypatch):
    def fake(method, path, token, data=None, params=None):
        if path == "/users/me":
            return {"data": {"name": "AgentBot", "email": "bot@example.com"}}
        return {"data": {"name": "Plan", "workspace": {"name": "W"}, "memberships": []}}
    monkeypatch.setattr(_asana, "request", fake)
    text = "\n".join(_asana.target_check_lines(GID, "TOK", ["a@example.com", "77"]))
    assert "posting as AgentBot <bot@example.com>" in text and "tagging a@example.com, 77" in text


# ---- review round 2 ------------------------------------------------------------------

def test_a_tag_rule_that_is_neither_email_nor_gid_is_a_named_problem():
    d, problem = _defaults.parse({"tag_never": ["Boss"]})
    assert problem and "tag_never" in problem and d == _defaults.EMPTY
    assert _defaults.parse({"tag_never": ["a@example.com", "123"]})[1] is None


def test_alias_lookup_uses_the_workspace_of_the_token_used(monkeypatch, defaults):
    defaults({"tag_never": ["boss@example.com"]})
    seen = []
    monkeypatch.setattr(_asana, "resolve_user_gid", lambda email, token, ws=None: seen.append(ws) or "42")
    assert _asana.tag_check([], ["42"], lambda: "TOK", "999")[0]
    assert seen == ["999"]


def test_target_check_account_comes_from_the_selected_token(monkeypatch, defaults, capsys):
    """A dry run whose mention lookup used another token must still name the account of
    the token the live post will use (--token-secret)."""
    defaults(DRAFT_FIRST)
    tokens = []

    def fake_fetch(*a, **k):
        tokens.append(k.get("secret_name") or "DEFAULT")
        return "TOK-" + tokens[-1]

    def fake(method, path, token, data=None, params=None):
        if path == "/users/me":
            return {"data": {"name": token, "email": ""}}
        return {"data": {"name": "Plan", "workspace": {"name": "W"}, "memberships": []}}
    monkeypatch.setattr(_asana, "request", fake)
    monkeypatch.setattr(post_comment, "fetch_token", fake_fetch)
    monkeypatch.setattr(sys, "argv", ["post_comment.py", GID, "--text", "hi", "--dry-run",
                                      "--token-secret", "other-token"])
    post_comment.main()
    assert "posting as TOK-other-token" in capsys.readouterr().out
