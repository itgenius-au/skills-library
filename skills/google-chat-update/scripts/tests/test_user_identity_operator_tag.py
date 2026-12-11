#!/usr/bin/env python3
"""--identity user (stored user OAuth, no DWD) and the operator tag (chat.operator_user_id).
No network: every token mint and HTTP call is stubbed."""
import importlib.util
import json
import pathlib
import re
import sys

import pytest

MOD_PATH = pathlib.Path(__file__).resolve().parents[1] / "chat-post.py"
_spec = importlib.util.spec_from_file_location("chat_post", MOD_PATH)
chat_post = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chat_post)

AGENT = "users/10001"
OP = "users/10002"
THREAD = "spaces/S/threads/T"


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("network or secret call in an offline test")
    monkeypatch.setattr(chat_post, "_load_sa_key", boom)
    monkeypatch.setattr(chat_post, "_http", boom)


# --- which secret --identity user reads -------------------------------------

def test_user_oauth_secret_with_its_own_project():
    got = chat_post.resolve_user_oauth({"user_oauth_secret": "k-oauth", "user_oauth_project": "p-agent",
                                        "gcp_project": "p-other", "personal_oauth_secret": "mine"})
    assert got == {"key": "user_oauth_secret", "secret": "k-oauth", "project": "p-agent"}


def test_user_oauth_secret_falls_back_to_gcp_project():
    got = chat_post.resolve_user_oauth({"user_oauth_secret": "k-oauth", "gcp_project": "p-chat"})
    assert got["project"] == "p-chat"


def test_personal_oauth_secret_is_the_fallback():
    got = chat_post.resolve_user_oauth({"personal_oauth_secret": "mine", "gcp_project": "p-chat"})
    assert got == {"key": "personal_oauth_secret", "secret": "mine", "project": "p-chat"}


def test_no_user_oauth_secret_is_a_config_error():
    with pytest.raises(SystemExit) as e:
        chat_post.resolve_user_oauth({"admin_sa_secret": "a", "dwd_subject": "me@example.com"})
    assert "user_oauth_secret" in str(e.value)


@pytest.mark.parametrize("info", [
    {"client_id": "c", "client_secret": "s", "refresh_token": "r"},
    {"installed": {"client_id": "c", "client_secret": "s"}, "refresh_token": "r"},
    {"web": {"client_id": "c", "client_secret": "s", "refresh_token": "r"}},
])
def test_user_oauth_fields_accept_every_client_layout(info):
    assert chat_post.user_oauth_fields(info) == ("c", "s", "r")


def test_user_write_token_refuses_a_secret_without_a_refresh_token(monkeypatch):
    monkeypatch.setattr(chat_post, "CHAT", {"user_oauth_secret": "k-oauth", "gcp_project": "p"})
    monkeypatch.setattr(chat_post, "_load_sa_key", lambda s, p=None: {"client_id": "c", "client_secret": "s"})
    with pytest.raises(SystemExit) as e:
        chat_post.user_write_token()
    assert "refresh_token" in str(e.value) and "k-oauth" in str(e.value)


def test_user_write_token_refreshes_without_narrowing_scopes(monkeypatch):
    import google.oauth2.credentials as gcreds

    seen = {}
    monkeypatch.setattr(chat_post, "CHAT", {"user_oauth_secret": "k-oauth", "user_oauth_project": "p-agent"})

    def load(secret, project=None):
        seen["load"] = (secret, project)
        return {"installed": {"client_id": "c", "client_secret": "s"}, "refresh_token": "r"}

    def refresh(self, request):
        seen["scopes"] = self.scopes
        seen["refresh_token"] = self.refresh_token
        self.token = "minted"

    monkeypatch.setattr(chat_post, "_load_sa_key", load)
    monkeypatch.setattr(gcreds.Credentials, "refresh", refresh)
    assert chat_post.user_write_token() == "minted"
    assert seen == {"load": ("k-oauth", "p-agent"), "scopes": None, "refresh_token": "r"}


# --- identity resolution and the sender check --------------------------------

def test_user_is_a_valid_identity(monkeypatch):
    monkeypatch.setattr(chat_post, "CHAT", {"default_write_identity": "user"})
    assert chat_post._resolve_identity(None) == "user"
    with pytest.raises(SystemExit):
        chat_post._resolve_identity("admin")


def test_write_token_routes_user_to_the_user_oauth_mint(monkeypatch):
    monkeypatch.setattr(chat_post, "user_write_token", lambda: "user-token")
    monkeypatch.setattr(chat_post, "self_write_token", lambda: pytest.fail("self path used"))
    monkeypatch.setattr(chat_post, "bot_write_token", lambda: pytest.fail("bot path used"))
    assert chat_post._write_token("user") == "user-token"


def _resp(sender, annotations=None):
    r = {"name": "spaces/S/messages/M.M", "thread": {"name": THREAD},
         "sender": {"name": sender, "type": "HUMAN"}}
    if annotations is not None:
        r["annotations"] = annotations
    return r


def test_user_sender_check_passes_for_the_agent(monkeypatch, capsys):
    monkeypatch.setattr(chat_post, "CHAT", {"self_user_id": AGENT})
    chat_post._verify_sender(_resp(AGENT), "user")
    assert "Sender: " in capsys.readouterr().out


def test_user_sender_check_fails_loudly_for_another_account(monkeypatch, capsys):
    monkeypatch.setattr(chat_post, "CHAT", {"self_user_id": AGENT})
    with pytest.raises(SystemExit) as e:
        chat_post._verify_sender(_resp(OP), "user")
    assert e.value.code == 3
    assert "user_oauth_secret" in capsys.readouterr().err


def test_user_sender_check_without_self_user_id(monkeypatch, capsys):
    monkeypatch.setattr(chat_post, "CHAT", {})
    with pytest.raises(SystemExit) as e:
        chat_post._verify_sender(_resp(AGENT), "user")
    assert e.value.code == 3 and "self_user_id" in capsys.readouterr().err
    chat_post._verify_sender(_resp(AGENT), "user", allow_unverified=True)
    assert "WARNING" in capsys.readouterr().err


# --- operator tag decision ---------------------------------------------------

@pytest.mark.parametrize("identity, kind, flag, chat, want", [
    ("bot", "post", None, {"operator_user_id": OP}, OP),
    ("user", "post", None, {"operator_user_id": OP, "self_user_id": AGENT}, OP),
    ("bot", "reply", None, {"operator_user_id": OP}, None),
    ("bot", "reply", True, {"operator_user_id": OP}, OP),
    ("user", "post", False, {"operator_user_id": OP}, None),
    ("self", "post", None, {"operator_user_id": OP}, None),
    ("self", "reply", True, {"operator_user_id": OP}, None),
    ("user", "post", True, {"operator_user_id": OP, "self_user_id": OP}, None),
    ("bot", "post", None, {}, None),
])
def test_operator_tag_target(identity, kind, flag, chat, want):
    assert chat_post.operator_tag_target(identity, kind, flag, chat) == want


def test_tag_operator_flag_without_config_is_an_error():
    with pytest.raises(SystemExit) as e:
        chat_post.operator_tag_target("bot", "reply", True, {})
    assert "operator_user_id" in str(e.value)


def test_a_malformed_operator_id_is_an_error():
    with pytest.raises(SystemExit):
        chat_post.operator_tag_target("bot", "post", None, {"operator_user_id": "op@example.com"})


@pytest.mark.parametrize("identity, kind, flag", [("self", "post", None), ("bot", "reply", None),
                                                  ("user", "post", False)])
def test_a_malformed_operator_id_does_not_block_a_post_that_would_not_tag(identity, kind, flag):
    assert chat_post.operator_tag_target(identity, kind, flag, {"operator_user_id": "op@example.com"}) is None


def test_user_write_token_turns_a_refresh_error_into_a_config_message(monkeypatch):
    import google.oauth2.credentials as gcreds
    from google.auth.exceptions import RefreshError

    monkeypatch.setattr(chat_post, "CHAT", {"user_oauth_secret": "k-oauth", "gcp_project": "p"})
    monkeypatch.setattr(chat_post, "_load_sa_key",
                        lambda s, p=None: {"client_id": "c", "client_secret": "s", "refresh_token": "r"})

    def refresh(self, request):
        raise RefreshError("invalid_grant: Token has been expired or revoked.")

    monkeypatch.setattr(gcreds.Credentials, "refresh", refresh)
    with pytest.raises(SystemExit) as e:
        chat_post.user_write_token()
    assert "chat.user_oauth_secret (k-oauth)" in str(e.value) and "invalid_grant" in str(e.value)


def test_user_write_token_never_prints_the_token_endpoint_response(monkeypatch):
    import google.oauth2.credentials as gcreds
    from google.auth.exceptions import RefreshError

    monkeypatch.setattr(chat_post, "CHAT", {"user_oauth_secret": "k-oauth", "gcp_project": "p"})
    monkeypatch.setattr(chat_post, "_load_sa_key",
                        lambda s, p=None: {"client_id": "c", "client_secret": "s", "refresh_token": "r"})

    def refresh(self, request):
        raise RefreshError("invalid_grant: CANARY-OAUTH-2209",
                           {"error": "invalid_grant", "error_description": "CANARY-OAUTH-2209"})

    monkeypatch.setattr(gcreds.Credentials, "refresh", refresh)
    with pytest.raises(SystemExit) as e:
        chat_post.user_write_token()
    assert "invalid_grant" in str(e.value) and "CANARY-OAUTH-2209" not in str(e.value)


def test_mention_is_appended_once():
    assert chat_post.add_operator_mention("hello", OP) == f"hello\n\ncc <{OP}>"
    already = f"<{OP}> please look"
    assert chat_post.add_operator_mention(already, OP) == already


# --- mention check after the post -------------------------------------------

def _mention(user):
    return {"type": "USER_MENTION", "startIndex": 0, "length": 5,
            "userMention": {"user": {"name": user, "type": "HUMAN"}, "type": "MENTION"}}


def test_mention_check_passes_on_a_user_mention_of_the_operator(capsys):
    chat_post._verify_operator_mention(_resp(AGENT, [_mention(OP)]), OP)
    assert f"Operator tagged: {OP}" in capsys.readouterr().out


@pytest.mark.parametrize("annotations", [None, [], [_mention(AGENT)]])
def test_mention_check_fails_loudly_without_one(annotations, capsys):
    with pytest.raises(SystemExit) as e:
        chat_post._verify_operator_mention(_resp(AGENT, annotations), OP)
    assert e.value.code == 4
    assert "IS live" in capsys.readouterr().err



# --- end to end through main() ----------------------------------------------
# A bot or user `post` never puts the operator cc in the opener: the opener goes out clean and the
# cc is the FIRST REPLY in the new thread (SKILL.md, "Tag the human operator").

OPENER_THREAD = "spaces/S/threads/NEW"


def _main(monkeypatch, capsys, chat, *argv):
    monkeypatch.setattr(chat_post, "CHAT", chat)
    monkeypatch.setattr(sys, "argv", ["chat-post.py", *argv])
    chat_post.main()
    return capsys.readouterr().out


def _blocks(out):
    """Split dry-run output into [(head line, payload dict), ...]: one block per DRY-RUN line."""
    parts = re.split(r"^(DRY-RUN .*)$", out, flags=re.M)
    return [(parts[i], json.loads(parts[i + 1])) for i in range(1, len(parts), 2)]


TAGGED = {"operator_user_id": OP, "self_user_id": AGENT}
CC = f"cc <{OP}>"


@pytest.mark.parametrize("argv, heads, texts", [
    # a bot or user post: the opener is clean, the cc is a second, threaded block
    (["post", "spaces/S", "hello", "--identity", "user", "--dry-run"],
     ["DRY-RUN post as user", "DRY-RUN cc reply as user"], ["hello", CC]),
    (["post", "spaces/S", "hello", "--identity", "bot", "--dry-run"],
     ["DRY-RUN post as bot", "DRY-RUN cc reply as bot"], ["hello", CC]),
    # every way the cc is off: one block, the opener alone
    (["post", "spaces/S", "hello", "--identity", "user", "--no-tag-operator", "--dry-run"],
     ["DRY-RUN post as user"], ["hello"]),
    (["post", "spaces/S", "hello", "--identity", "self", "--dry-run"], ["DRY-RUN post as self"], ["hello"]),
    # replies are unchanged: no cc by default, and --tag-operator appends it to the reply text
    (["reply", THREAD, "hello", "--identity", "bot", "--dry-run"], ["DRY-RUN reply as bot"], ["hello"]),
    (["reply", THREAD, "hello", "--identity", "user", "--tag-operator", "--dry-run"],
     ["DRY-RUN reply as user"], [f"hello\n\n{CC}"]),
])
def test_dry_run_payloads(monkeypatch, capsys, argv, heads, texts):
    got = _blocks(_main(monkeypatch, capsys, TAGGED, *argv))
    assert [h.split(" -> ")[0].split(" (")[0] for h, _ in got] == heads
    assert [b["text"] for _, b in got] == texts


def test_dry_run_cc_reply_names_the_thread_and_the_reply_option(monkeypatch, capsys):
    (_, opener), (head, cc) = _blocks(_main(monkeypatch, capsys, TAGGED, "post", "spaces/S", "hello",
                                            "--identity", "user", "--dry-run"))
    assert "<users/" not in opener["text"] and "thread" not in opener
    assert cc["thread"]["name"].startswith("<") and cc["text"] == CC
    assert "first reply in the new thread" in head
    assert "spaces/S/messages?messageReplyOption=REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD" in head


def test_dry_run_shows_no_cc_block_when_the_text_already_holds_the_operator(monkeypatch, capsys):
    argv = ["post", "spaces/S", f"<{OP}> look", "--identity", "user", "--allow-long-post", "single message",
            "--dry-run"]
    out = _main(monkeypatch, capsys, TAGGED, *argv)
    assert out.count("DRY-RUN") == 1 and "DRY-RUN cc reply" not in out


def test_dry_run_needs_no_operator_config_for_a_plain_post(monkeypatch, capsys):
    assert len(_blocks(_main(monkeypatch, capsys, {}, "post", "spaces/S", "hello", "--dry-run"))) == 1


def test_both_tag_flags_is_a_usage_error(monkeypatch, capsys):
    with pytest.raises(SystemExit) as e:
        _main(monkeypatch, capsys, TAGGED, "post", "spaces/S", "hi", "--tag-operator", "--no-tag-operator")
    assert e.value.code == 2


EVENTS = []   # ("http", url) and ("sleep", seconds), in the order they happen


@pytest.fixture(autouse=True)
def _no_real_sleep(monkeypatch):
    """The cc waits before its write (Chat allows one write per second per space): record it, never sleep."""
    EVENTS.clear()
    monkeypatch.setattr(chat_post.time, "sleep", lambda secs: EVENTS.append(("sleep", secs)))


def _live(monkeypatch, *responses):
    """Stub _http: each call returns the next response; an Exception instance is raised, and a
    SystemExit instance is raised as the real _http does after it prints an HTTP error."""
    calls, queue = [], list(responses)

    def fake_http(method, url, token, body=None, tolerate=()):
        calls.append((method, url, token, body))
        EVENTS.append(("http", url))
        item = queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    monkeypatch.setattr(chat_post, "_http", fake_http)
    monkeypatch.setattr(chat_post, "_write_token", lambda identity: f"{identity}-token")
    return calls


def _opener_resp(sender=AGENT, thread=OPENER_THREAD, name="spaces/S/messages/NEW.NEW"):
    return {"name": name, "thread": {"name": thread}, "sender": {"name": sender, "type": "HUMAN"}}


def _cc_resp(thread=OPENER_THREAD, annotations=None):
    r = _opener_resp(name="spaces/S/messages/NEW.CC", thread=thread)
    r["annotations"] = [_mention(OP)] if annotations is None else annotations
    return r


def _post(monkeypatch, chat, *extra, text="hello", identity="user"):
    monkeypatch.setattr(chat_post, "CHAT", chat)
    monkeypatch.setattr(sys, "argv", ["chat-post.py", "post", "spaces/S", text, "--identity", identity, *extra])
    chat_post.main()


def test_live_post_sends_a_clean_opener_then_the_cc_as_the_first_reply(monkeypatch, capsys):
    calls = _live(monkeypatch, _opener_resp(), _cc_resp())
    _post(monkeypatch, TAGGED)
    out = capsys.readouterr().out
    assert len(calls) == 2
    (m1, u1, t1, b1), (m2, u2, t2, b2) = calls
    assert u1 == "https://chat.googleapis.com/v1/spaces/S/messages" and b1 == {"text": "hello"}
    assert u2 == ("https://chat.googleapis.com/v1/spaces/S/messages"
                  "?messageReplyOption=REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD")
    assert m1 == m2 == "POST"
    assert b2 == {"text": CC, "thread": {"name": OPENER_THREAD}}
    assert t1 == t2 == "user-token"
    # the opener's lines come first and only ONE Thread: line prints (callers keep the first)
    assert out.splitlines()[:4] == ["Posted: spaces/S/messages/NEW.NEW", f"Thread: {OPENER_THREAD}",
                                    "URL: https://chat.google.com/room/S/NEW", f"Sender: {AGENT}"]
    assert out.count("Thread:") == 1 and out.count("URL:") == 1
    assert "Operator cc reply: spaces/S/messages/NEW.CC" in out and f"Operator tagged: {OP}" in out
    assert "NOTE" not in out


OPENER_URL = "https://chat.googleapis.com/v1/spaces/S/messages"
CC_URL = OPENER_URL + "?messageReplyOption=REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD"


def test_the_cc_waits_a_second_after_the_opener_not_before_it(monkeypatch, capsys):
    _live(monkeypatch, _opener_resp(), _cc_resp())
    _post(monkeypatch, TAGGED)
    assert EVENTS == [("http", OPENER_URL), ("sleep", chat_post.CC_PACE_SECONDS), ("http", CC_URL)]
    assert chat_post.CC_PACE_SECONDS >= 1.0           # Chat's limit: one write per second per space


def test_a_rate_limited_cc_is_retried_once_after_a_longer_wait(monkeypatch, capsys):
    calls = _live(monkeypatch, _opener_resp(), {"__tolerated__": 429}, _cc_resp())
    _post(monkeypatch, TAGGED)
    out = capsys.readouterr().out
    assert [c[1] for c in calls] == [OPENER_URL, CC_URL, CC_URL]       # the opener is never sent twice
    assert [e for e in EVENTS if e[0] == "sleep"] == [("sleep", chat_post.CC_PACE_SECONDS),
                                                      ("sleep", chat_post.CC_PACE_SECONDS * 2)]
    assert f"Operator tagged: {OP}" in out


def test_a_cc_rate_limited_twice_exits_4_and_never_resends_the_opener(monkeypatch, capsys):
    calls = _live(monkeypatch, _opener_resp(), {"__tolerated__": 429}, {"__tolerated__": 429})
    with pytest.raises(SystemExit) as e:
        _post(monkeypatch, TAGGED)
    err = capsys.readouterr().err
    assert e.value.code == 4 and [c[1] for c in calls] == [OPENER_URL, CC_URL, CC_URL]
    assert "OPERATOR CC REPLY FAILED" in err and "429" in err and "Do NOT re-post the opener" in err
    assert err.count("OPERATOR CC REPLY FAILED") == 1


def test_a_429_on_the_opener_is_not_swallowed(monkeypatch, capsys):
    # only the cc call tolerates a 429; the opener keeps the plain _http error path (exit 1)
    seen = []

    def fake_http(method, url, token, body=None, tolerate=()):
        seen.append(tolerate)
        raise SystemExit(1)

    monkeypatch.setattr(chat_post, "_http", fake_http)
    monkeypatch.setattr(chat_post, "_write_token", lambda identity: "t")
    with pytest.raises(SystemExit) as e:
        _post(monkeypatch, TAGGED)
    assert e.value.code == 1 and seen == [()]


def test_the_bot_identity_gets_the_same_two_messages(monkeypatch, capsys):
    calls = _live(monkeypatch, _opener_resp(sender="users/BOT"), _cc_resp())
    _post(monkeypatch, {"operator_user_id": OP, "bot_user_id": "users/BOT"}, identity="bot")
    assert [c[3].get("text") for c in calls] == ["hello", CC] and {c[2] for c in calls} == {"bot-token"}


@pytest.mark.parametrize("extra, chat, identity", [
    (["--no-tag-operator"], TAGGED, "user"),                                        # turned off
    ([], TAGGED, "self"),                                                           # the operator's own post
    ([], {"operator_user_id": OP, "self_user_id": OP}, "user"),                     # the account IS the operator
    ([], {"self_user_id": AGENT}, "user"),                                          # no operator configured
])
def test_no_cc_reply_when_the_tag_is_off(monkeypatch, capsys, extra, chat, identity):
    calls = _live(monkeypatch, _opener_resp(sender=chat["self_user_id"]))
    _post(monkeypatch, chat, *extra, identity=identity)
    assert len(calls) == 1 and calls[0][3] == {"text": "hello"}
    assert "Operator" not in capsys.readouterr().out


def test_a_wrong_sender_on_the_opener_stops_before_any_cc(monkeypatch, capsys):
    calls = _live(monkeypatch, _opener_resp(sender=OP))
    with pytest.raises(SystemExit) as e:
        _post(monkeypatch, TAGGED)
    assert e.value.code == 3 and len(calls) == 1


def test_a_failed_opener_never_tries_the_cc(monkeypatch, capsys):
    calls = _live(monkeypatch, SystemExit(1))
    with pytest.raises(SystemExit) as e:
        _post(monkeypatch, TAGGED)
    assert e.value.code == 1 and len(calls) == 1


# failure paths: the opener is live, the cc is not confirmed -> exit 4, the opener is never re-posted

@pytest.mark.parametrize("failure", [SystemExit(1), TimeoutError("read timed out"), ValueError("bad json")])
def test_cc_reply_failure_exits_4_and_says_not_to_repost_the_opener(monkeypatch, capsys, failure):
    calls = _live(monkeypatch, _opener_resp(), failure)
    with pytest.raises(SystemExit) as e:
        _post(monkeypatch, TAGGED)
    err = capsys.readouterr().err
    assert e.value.code == 4 and len(calls) == 2          # one try for the cc, no retry, no second opener
    assert "OPERATOR CC REPLY FAILED" in err and "IS live" in err
    assert "spaces/S/messages/NEW.NEW" in err and OPENER_THREAD in err
    assert "Do NOT re-post the opener" in err and "--tag-operator" in err
    # an unknown outcome (a timeout) may have created the cc: read the thread before sending another
    assert f"read-thread {OPENER_THREAD} --full" in err and "may already be live" in err
    assert "chat-post.py list spaces/S --limit 5" in err       # a DM or unthreaded space: read the space
    assert f"reply {OPENER_THREAD} <text> --identity user --tag-operator" in err


def test_an_opener_response_without_a_thread_name_exits_4_without_a_second_call(monkeypatch, capsys):
    calls = _live(monkeypatch, {"name": "spaces/S/messages/NEW.NEW", "sender": {"name": AGENT}})
    with pytest.raises(SystemExit) as e:
        _post(monkeypatch, TAGGED)
    err = capsys.readouterr().err
    assert e.value.code == 4 and len(calls) == 1
    assert "OPERATOR CC REPLY FAILED" in err and "no thread name" in err and "Do NOT re-post the opener" in err
    assert "None" not in err and "chat-post.py list spaces/S" in err and "--tag-operator" in err


@pytest.mark.parametrize("annotations", [[], [_mention(AGENT)]])
def test_a_cc_reply_without_the_mention_exits_4(monkeypatch, capsys, annotations):
    _live(monkeypatch, _opener_resp(), _cc_resp(annotations=annotations))
    with pytest.raises(SystemExit) as e:
        _post(monkeypatch, TAGGED)
    err = capsys.readouterr().err
    assert e.value.code == 4 and "OPERATOR TAG CHECK FAILED" in err and "cc reply IS live" in err
    assert "Do NOT re-post" in err


def test_unthreaded_space_the_cc_lands_in_a_new_thread_and_is_reported_not_failed(monkeypatch, capsys):
    _live(monkeypatch, _opener_resp(), _cc_resp(thread="spaces/S/threads/OTHER"))
    _post(monkeypatch, TAGGED)
    out = capsys.readouterr().out
    assert "NOTE: " in out and "own message" in out and "spaces/S/threads/OTHER" in out
    assert f"Operator tagged: {OP}" in out


def test_a_text_that_already_holds_the_operator_is_not_tagged_twice(monkeypatch, capsys):
    # only reachable with --allow-long-post: the opener rule refuses a mention otherwise
    opener = _opener_resp()
    opener["annotations"] = [_mention(OP)]
    calls = _live(monkeypatch, opener)
    _post(monkeypatch, TAGGED, "--allow-long-post", "single message", text=f"<{OP}> please look")
    assert len(calls) == 1 and calls[0][3] == {"text": f"<{OP}> please look"}
    assert f"Operator tagged: {OP}" in capsys.readouterr().out


def test_another_persons_mention_does_not_stand_in_for_the_operator_cc(monkeypatch, capsys):
    # --allow-long-post lifts the opener rule, but only the OPERATOR's mention suppresses the cc reply
    calls = _live(monkeypatch, _opener_resp(), _cc_resp())
    _post(monkeypatch, TAGGED, "--allow-long-post", "single message", text="Hi <users/777>, notice")
    assert [c[3]["text"] for c in calls] == ["Hi <users/777>, notice", CC]


def test_a_text_that_holds_the_operator_without_a_real_mention_exits_4(monkeypatch, capsys):
    calls = _live(monkeypatch, _opener_resp())
    with pytest.raises(SystemExit) as e:
        _post(monkeypatch, TAGGED, "--allow-long-post", "single message", text=f"<{OP}> please look")
    assert e.value.code == 4 and len(calls) == 1


def test_a_reply_with_tag_operator_is_unchanged(monkeypatch, capsys):
    calls = _live(monkeypatch, _cc_resp())
    monkeypatch.setattr(chat_post, "CHAT", TAGGED)
    monkeypatch.setattr(sys, "argv", ["chat-post.py", "reply", THREAD, "first reply", "--identity", "user",
                                      "--tag-operator"])
    chat_post.main()
    assert len(calls) == 1 and calls[0][3]["text"] == f"first reply\n\n{CC}"
    assert calls[0][3]["thread"] == {"name": THREAD} and f"Operator tagged: {OP}" in capsys.readouterr().out


def test_a_plain_reply_sends_no_cc(monkeypatch, capsys):
    calls = _live(monkeypatch, _opener_resp())
    monkeypatch.setattr(chat_post, "CHAT", TAGGED)
    monkeypatch.setattr(sys, "argv", ["chat-post.py", "reply", THREAD, "again", "--identity", "user"])
    chat_post.main()
    assert len(calls) == 1 and calls[0][3] == {"text": "again", "thread": {"name": THREAD}}


@pytest.mark.parametrize("cmd", [["post", "spaces/S"], ["reply", THREAD]])
def test_live_user_post_without_self_user_id_refuses_before_posting(monkeypatch, capsys, cmd):
    calls = _live(monkeypatch, _opener_resp())
    monkeypatch.setattr(chat_post, "CHAT", {"operator_user_id": OP})
    monkeypatch.setattr(sys, "argv", ["chat-post.py", *cmd, "hello", "--identity", "user"])
    with pytest.raises(SystemExit) as e:
        chat_post.main()
    assert "Nothing was posted" in str(e.value) and calls == []


def test_live_user_post_without_self_user_id_posts_when_unverified_is_allowed(monkeypatch, capsys):
    calls = _live(monkeypatch, _opener_resp(), _cc_resp())
    _post(monkeypatch, {"operator_user_id": OP}, "--allow-unverified")
    assert len(calls) == 2 and "WARNING" in capsys.readouterr().err


# --- the cc really is a mention of the operator, not of someone else --------------------------------

def test_the_mention_check_names_the_cc_reply(capsys):
    with pytest.raises(SystemExit) as e:
        chat_post._verify_operator_mention(_cc_resp(annotations=[]), OP, "cc reply")
    assert e.value.code == 4 and "cc reply IS live" in capsys.readouterr().err


def test_a_cc_response_without_a_thread_field_prints_no_unthreaded_note(monkeypatch, capsys):
    cc = _cc_resp()
    del cc["thread"]
    _live(monkeypatch, _opener_resp(), cc)
    _post(monkeypatch, TAGGED)
    out = capsys.readouterr().out
    assert "NOTE" not in out and f"Operator tagged: {OP}" in out
