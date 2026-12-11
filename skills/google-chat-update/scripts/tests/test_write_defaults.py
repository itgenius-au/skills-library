"""write_defaults.post_mode for google-chat-update, and the proof that no setting changes
nothing (every unattended agent has no block). Offline: the command functions are replaced."""
import importlib.util
import pathlib
import sys

import pytest

MOD_PATH = pathlib.Path(__file__).resolve().parents[1] / "chat-post.py"
_spec = importlib.util.spec_from_file_location("chat_post_wd", MOD_PATH)
chat_post = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chat_post)

# (argv, function main() must reach), live form first.
LIVE = [
    (["post", "spaces/S", "hi"], "cmd_post"),
    (["reply", "spaces/S/threads/T", "hi"], "cmd_reply"),
    (["edit", "spaces/S/messages/T.M", "hi", "--yes"], "cmd_edit"),
    (["delete", "spaces/S/messages/T.M", "--yes"], "cmd_delete"),
    (["move-into-thread", "spaces/S/messages/T.M", "--yes"], "cmd_move_into_thread"),
]
NOT_LIVE = [
    (["post", "spaces/S", "hi", "--dry-run"], "cmd_post"),
    (["reply", "spaces/S/threads/T", "hi", "--dry-run"], "cmd_reply"),
    (["edit", "spaces/S/messages/T.M", "hi"], "cmd_edit"),
    (["edit", "spaces/S/messages/T.M", "hi", "--yes", "--dry-run"], "cmd_edit"),
    (["delete", "spaces/S/messages/T.M"], "cmd_delete"),
    (["delete", "spaces/S/messages/T.M", "--yes", "--dry-run"], "cmd_delete"),
    (["move-into-thread", "spaces/S/messages/T.M"], "cmd_move_into_thread"),
    (["react", "spaces/S/messages/T.M"], "cmd_react"),
    (["react-opener", "spaces/S/threads/T"], "cmd_react_opener"),
    (["unreact-opener", "spaces/S/threads/T"], "cmd_unreact_opener"),
]
UNATTENDED = [None, {}, {"post_mode": ""}, {"post_mode": None}, {"post_mode": "post"},
              {"post_mode": "", "max_summary_chars": 0, "tag_never": [], "tag_always": [],
               "save_place": {"asana_project_gid": ""}}]


def run_main(monkeypatch, argv, block, approved=False):
    monkeypatch.setattr(chat_post, "CONFIG", {} if block is None else {"write_defaults": block})
    reached = []
    target = next(fn for a, fn in LIVE + NOT_LIVE if a == argv)
    monkeypatch.setattr(chat_post, target, lambda *a, **k: reached.append(1))
    monkeypatch.setattr(sys, "argv", ["chat-post.py"] + argv + (["--approved"] if approved else []))
    try:
        chat_post.main()
        return None, bool(reached)
    except SystemExit as e:
        return str(e.code), bool(reached)


@pytest.mark.parametrize("block", UNATTENDED, ids=lambda b: repr(b)[:40])
def test_every_command_runs_unchanged_with_no_setting(monkeypatch, block):
    for argv, _ in LIVE + NOT_LIVE:
        code, reached = run_main(monkeypatch, argv, block)
        assert reached and code is None, (argv, code)


def test_draft_first_stops_each_live_write_before_the_command(monkeypatch):
    for argv, _ in LIVE:
        code, reached = run_main(monkeypatch, argv, {"post_mode": "draft-first"})
        assert not reached, argv
        assert "draft-first" in code and "--approved" in code, argv


def test_draft_first_with_approved_runs(monkeypatch):
    for argv, _ in LIVE:
        code, reached = run_main(monkeypatch, argv, {"post_mode": "draft-first"}, approved=True)
        assert reached and code is None, argv


def test_draft_first_never_stops_previews_dry_runs_or_reactions(monkeypatch):
    for argv, _ in NOT_LIVE:
        code, reached = run_main(monkeypatch, argv, {"post_mode": "draft-first"})
        assert reached and code is None, argv


@pytest.mark.parametrize("block", [{"post_mode": "draft_first"}, {"post_mode": 3},
                                   {"post_mode": ["post"]}, "draft-first"], ids=repr)
def test_a_typo_never_turns_draft_first_into_posting(monkeypatch, block):
    code, reached = run_main(monkeypatch, LIVE[0][0], block)
    assert not reached and "write_defaults" in code
    assert run_main(monkeypatch, NOT_LIVE[0][0], block)[1]
