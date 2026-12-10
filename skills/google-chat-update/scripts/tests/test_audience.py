"""`post --audience` and `reply --audience`: who can read the space. The real _http runs; urlopen and
the tokens are stubbed. Positive control: a space with one external member must exit 3.
Also the resolved-thread warning that `reply` prints."""
import datetime
import hashlib
import importlib.util
import io
import json
import pathlib
import sys
import urllib.error
import urllib.parse

import pytest

MOD_PATH = pathlib.Path(__file__).resolve().parents[1] / "chat-post.py"
_spec = importlib.util.spec_from_file_location("chat_post", MOD_PATH)
chat_post = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chat_post)

SPACE = "spaces/AAAA"
THREAD = "spaces/AAAA/threads/T1"
STAFF = {"1001": "ann@example.com", "1002": "Bob@Example.com"}
OUTSIDE = {"2001": "cy@example.org"}


def member(uid, mtype="HUMAN"):
    return {"member": {"name": f"users/{uid}", "type": mtype}, "role": "ROLE_MEMBER", "state": "JOINED"}


@pytest.fixture
def chat(monkeypatch):
    """A fake Chat + Directory. Set .members (membership dicts), .emails ({id: email}),
    .fail (substring of a URL that gets HTTP 500)."""
    class Fake:
        members = [member("1001"), member("1002")]
        emails = dict(STAFF)
        fail = None
        messages = []
        pages = None
        calls = []

    fake = Fake()
    fake.calls = []

    def urlopen(req, timeout=None):
        url = req.full_url
        fake.calls.append((req.get_method(), url))
        assert req.get_method() == "GET"
        if fake.fail and fake.fail in url:
            raise urllib.error.HTTPError(url, 500, "x", {}, io.BytesIO(b"{}"))
        if "/members" in url:
            if fake.pages:
                token = urllib.parse.parse_qs(urllib.parse.urlparse(url).query).get("pageToken", [None])[0]
                body = fake.pages[token]
                return io.BytesIO(json.dumps(body).encode())
            return io.BytesIO(json.dumps({"memberships": fake.members}).encode())
        if "/directory/v1/users/" in url:
            uid = url.split("/users/", 1)[1].split("?", 1)[0]
            if uid not in fake.emails:
                raise urllib.error.HTTPError(url, 404, "x", {}, io.BytesIO(b"{}"))
            return io.BytesIO(json.dumps({"primaryEmail": fake.emails[uid]}).encode())
        if "/messages" in url:
            return io.BytesIO(json.dumps({"messages": fake.messages}).encode())
        raise AssertionError(url)

    monkeypatch.setattr(chat_post, "CHAT", {})
    monkeypatch.setattr(chat_post, "CONFIG", {"internal_domains": ["example.com"]})
    monkeypatch.setattr(chat_post, "members_token", lambda: "TOK")
    monkeypatch.setattr(chat_post, "directory_token", lambda: "TOK")
    monkeypatch.setattr(chat_post.urllib.request, "urlopen", urlopen)
    return fake


def audience(capsys):
    code = chat_post.cmd_audience(SPACE)
    return code, capsys.readouterr().out


def test_all_internal_exits_0(chat, capsys):
    code, out = audience(capsys)
    assert code == 0 and out.strip() == "Audience: internal (2)"


def test_positive_control_one_external_member_exits_3_and_names_the_domain_only(chat, capsys):
    chat.members.append(member("2001"))
    chat.emails.update(OUTSIDE)
    code, out = audience(capsys)
    assert code == 3
    assert out.splitlines()[0] == "EXTERNAL: 1 (example.org)"
    assert "@" not in out and "cy" not in out


def test_a_member_missing_from_the_directory_fails_closed(chat, capsys):
    chat.members.append(member("2002"))   # not in .emails: the directory answers 404
    code, out = audience(capsys)
    assert code == 3 and "unresolved" in out


def test_a_group_that_cannot_be_expanded_fails_closed(chat, capsys):
    chat.members.append({"groupMember": {"name": "groups/777"}, "role": "ROLE_MEMBER", "state": "JOINED"})
    code, out = audience(capsys)
    assert code == 3 and "a group is not expanded" in out


def test_an_invited_outsider_counts(chat, capsys):
    ms = member("2001")
    ms["state"] = "INVITED"
    chat.members.append(ms)
    chat.emails.update(OUTSIDE)
    assert audience(capsys)[0] == 3


def test_bots_are_counted_not_checked(chat, capsys):
    chat.members.append(member("3001", "BOT"))
    code, out = audience(capsys)
    assert code == 0 and "bots in the space (not checked): 1" in out


@pytest.mark.parametrize("fail", ["/members", "/directory/v1/users/"])
def test_a_failed_read_fails_closed(chat, capsys, fail):
    chat.fail = fail
    code, out = audience(capsys)
    assert code == 3 and "lookup-failed" in out


def test_every_page_of_the_member_list_is_read(chat, capsys):
    chat.emails.update(OUTSIDE)
    chat.pages = {None: {"memberships": [member("1001")], "nextPageToken": "P2"},
                  "P2": {"memberships": [member("2001")]}}
    code, out = audience(capsys)
    assert code == 3 and "example.org" in out        # the outsider is on page 2


def test_a_repeating_page_token_fails_closed_instead_of_looping(chat, capsys):
    chat.pages = {None: {"memberships": [member("1001")], "nextPageToken": "P2"},
                  "P2": {"memberships": [member("1002")], "nextPageToken": "P2"}}
    code, out = audience(capsys)
    assert code == 3 and "did not end" in out


def test_no_members_at_all_fails_closed(chat, capsys):
    chat.members = []
    assert audience(capsys)[0] == 3


def test_no_admin_dwd_fails_closed(chat, monkeypatch, capsys):
    def no_token():
        raise SystemExit("chat.admin_sa_secret is not set")
    monkeypatch.setattr(chat_post, "members_token", no_token)
    code, out = audience(capsys)
    assert code == 3 and "could not read the member list" in out


@pytest.mark.parametrize("email", ["x@example.com.evil.test", "x@evilexample.test", "x@sub.example.com"])
def test_lookalike_domains_are_external(chat, capsys, email):
    chat.members.append(member("2001"))
    chat.emails["2001"] = email
    assert audience(capsys)[0] == 3


def test_configured_domains_apply(chat, monkeypatch, capsys):
    monkeypatch.setattr(chat_post, "CONFIG", {"audience": {"internal_domains": ["example.org"]}})
    chat.members = [member("2001")]
    chat.emails = dict(OUTSIDE)
    assert audience(capsys)[0] == 0


def test_the_check_only_reads(chat, capsys):
    audience(capsys)
    assert {m for m, _ in chat.calls} == {"GET"}


def test_invalid_space_name_is_refused():
    with pytest.raises(SystemExit):
        chat_post.cmd_audience("nonsense")


# --- the flags ---------------------------------------------------------------------------

def run_main(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["chat-post.py", *argv])
    with pytest.raises(SystemExit) as e:
        chat_post.main()
    return e.value.code


def test_post_audience_needs_no_text_and_posts_nothing(chat, monkeypatch, capsys):
    assert run_main(monkeypatch, "post", SPACE, "--audience") == 0
    assert "Audience: internal (2)" in capsys.readouterr().out


AGENT_CHAT = {"user_oauth_secret": "agent-oauth", "self_user_id": "users/42",
              "agent_user_ids": ["users/42"]}


@pytest.mark.parametrize("cfg, ident, code, expect", [
    ({}, "bot", 0, "Identity: agent (bot)"),
    (AGENT_CHAT, "user", 0, "Identity: agent (user"),
    ({}, "self", 4, "Identity: PERSON"),
    # --identity user is a person without an explicit agent list, or when the token is the person's own
    ({"user_oauth_secret": "x", "self_user_id": "users/42"}, "user", 4, "Identity: PERSON"),
    ({**AGENT_CHAT, "agent_user_ids": ["users/7"]}, "user", 4, "Identity: PERSON"),
    ({**AGENT_CHAT, "agent_user_ids": "users/42"}, "user", 4, "Identity: PERSON"),
    ({"personal_oauth_secret": "mine", "self_user_id": "users/42", "agent_user_ids": ["users/42"]},
     "user", 4, "Identity: PERSON"),     # falls back to the person's own OAuth
    ({}, "user", 4, "Identity: PERSON"),
])
def test_audience_names_the_identity_and_a_person_exits_4(chat, monkeypatch, capsys, cfg, ident, code, expect):
    monkeypatch.setattr(chat_post, "CHAT", cfg)
    monkeypatch.setattr(chat_post, "CONFIG", {**cfg, "internal_domains": ["example.com"]})
    assert run_main(monkeypatch, "post", SPACE, "--audience", "--identity", ident) == code
    assert expect in capsys.readouterr().out


def test_an_external_space_exits_3_even_for_a_person_identity(chat, monkeypatch, capsys):
    chat.members.append(member("2001"))
    chat.emails.update(OUTSIDE)
    assert run_main(monkeypatch, "post", SPACE, "--audience", "--identity", "self") == 3


def test_post_audience_exit_3_for_an_external_space(chat, monkeypatch, capsys):
    chat.members.append(member("2001"))
    chat.emails.update(OUTSIDE)
    assert run_main(monkeypatch, "post", SPACE, "hi", "--audience") == 3


def test_reply_audience_uses_the_threads_space_and_prints_warnings(chat, monkeypatch, capsys):
    chat.messages = [{"text": "thanks, sorted", "createTime": "2020-01-01T00:00:00Z"}]
    monkeypatch.setattr(chat_post, "read_token", lambda *a: "TOK")
    assert run_main(monkeypatch, "reply", THREAD, "--audience") == 0
    out = capsys.readouterr().out
    assert "Audience: internal (2)" in out and "reads like a close" in out


def test_audience_is_not_stopped_by_the_draft_first_setting(chat, monkeypatch, capsys):
    monkeypatch.setattr(chat_post, "CONFIG", {"internal_domains": ["example.com"],
                                              "write_defaults": {"post_mode": "draft-first"}})
    assert run_main(monkeypatch, "post", SPACE, "--audience") == 0


# --- the resolved-thread warning ---------------------------------------------------------

NOW = datetime.datetime(2026, 11, 30, 12, 0, tzinfo=datetime.timezone.utc)


def warn(chat, text, created):
    chat.messages = [{"text": text, "createTime": created}]
    return chat_post.thread_warnings(THREAD, "TOK", now=NOW)


def test_a_close_word_in_the_newest_message_warns(chat):
    out = warn(chat, "perfect, thanks", "2026-11-30T11:30:00Z")
    assert len(out) == 1 and out[0].startswith("WARNING") and "close" in out[0]


def test_a_quiet_thread_warns(chat):
    out = warn(chat, "still checking", "2026-11-28T11:00:00Z")
    assert len(out) == 1 and "24 hours" in out[0]


def test_a_live_active_thread_gives_no_warning(chat):
    assert warn(chat, "still checking", "2026-11-30T11:00:00Z") == []


def test_a_failed_read_says_it_did_not_check_rather_than_staying_silent(chat):
    chat.fail = "/messages"
    out = chat_post.thread_warnings(THREAD, "TOK", now=NOW)
    assert len(out) == 1 and out[0].startswith("NOTE") and "not checked" in out[0]


def test_live_reply_prints_the_warning_to_stderr_and_still_posts(chat, monkeypatch, capsys, tmp_path):
    chat.messages = [{"text": "resolved", "createTime": "2020-01-01T00:00:00Z"}]
    posted = []
    monkeypatch.setattr(chat_post, "read_token", lambda *a: "TOK")
    monkeypatch.setattr(chat_post, "_resolve_identity", lambda a: "bot")
    monkeypatch.setattr(chat_post, "operator_tag_target", lambda *a, **k: None)
    monkeypatch.setattr(chat_post, "_require_user_sender_config", lambda *a: None)
    monkeypatch.setattr(chat_post, "_write_token", lambda i: "WTOK")
    monkeypatch.setattr(chat_post, "_verify_sender", lambda *a, **k: None)
    real_http = chat_post._http

    def http(method, url, token, body=None, tolerate=()):
        if method == "POST":
            posted.append(body)
            return {}
        return real_http(method, url, token, body, tolerate)

    monkeypatch.setattr(chat_post, "_http", http)
    monkeypatch.setattr(sys, "argv", ["chat-post.py", "reply", THREAD, "hello"])
    chat_post.main()
    err = capsys.readouterr().err
    assert "WARNING" in err and posted == [{"text": "hello", "thread": {"name": THREAD}}]


# --- --internal-no-go: the check runs inside the live command ----------------------------------

@pytest.fixture
def live(chat, monkeypatch):
    posted = []
    real_http = chat_post._http

    def http(method, url, token, body=None, tolerate=()):
        if method == "POST":
            posted.append(body)
            return {}
        return real_http(method, url, token, body, tolerate)

    monkeypatch.setattr(chat_post, "_http", http)
    monkeypatch.setattr(chat_post, "read_token", lambda *a: "TOK")
    monkeypatch.setattr(chat_post, "operator_tag_target", lambda *a, **k: None)
    monkeypatch.setattr(chat_post, "_require_user_sender_config", lambda *a: None)
    monkeypatch.setattr(chat_post, "_write_token", lambda i: "WTOK")
    monkeypatch.setattr(chat_post, "_verify_sender", lambda *a, **k: None)
    return posted


def go(monkeypatch, *argv):
    monkeypatch.setattr(sys, "argv", ["chat-post.py", *argv])
    chat_post.main()


@pytest.mark.parametrize("argv", [["post", SPACE, "hi", "--identity", "bot", "--internal-no-go"],
                                  ["reply", THREAD, "hi", "--identity", "bot", "--internal-no-go"]])
def test_internal_no_go_posts_for_an_internal_space_under_an_agent(live, monkeypatch, argv):
    go(monkeypatch, *argv)
    assert len(live) == 1


@pytest.mark.parametrize("argv", [["post", SPACE, "hi", "--identity", "bot", "--internal-no-go"],
                                  ["reply", THREAD, "hi", "--identity", "bot", "--internal-no-go"]])
def test_internal_no_go_posts_nothing_for_an_external_space(chat, live, monkeypatch, argv):
    chat.members.append(member("2001"))
    chat.emails.update(OUTSIDE)
    with pytest.raises(SystemExit) as e:
        go(monkeypatch, *argv)
    assert "nothing posted" in str(e.value) and live == []


@pytest.mark.parametrize("argv", [["post", SPACE, "hi", "--identity", "self", "--internal-no-go"],
                                  ["reply", THREAD, "hi", "--identity", "self", "--internal-no-go"]])
def test_internal_no_go_posts_nothing_as_a_person(live, monkeypatch, argv):
    with pytest.raises(SystemExit) as e:
        go(monkeypatch, *argv)
    assert "audience exit 4" in str(e.value) and live == []


def test_internal_no_go_posts_nothing_when_a_group_cannot_be_expanded(chat, live, monkeypatch):
    chat.members.append({"groupMember": {"name": "groups/1"}, "role": "ROLE_MEMBER", "state": "JOINED"})
    with pytest.raises(SystemExit):
        go(monkeypatch, "post", SPACE, "hi", "--identity", "bot", "--internal-no-go")
    assert live == []


def test_internal_no_go_does_not_skip_the_draft_first_setting(chat, live, monkeypatch):
    monkeypatch.setattr(chat_post, "CONFIG", {"write_defaults": {"post_mode": "draft-first"}})
    with pytest.raises(SystemExit) as e:
        go(monkeypatch, "post", SPACE, "hi", "--identity", "bot", "--internal-no-go")
    assert "draft-first" in str(e.value) and live == []


def test_a_post_without_the_flag_is_unchanged(live, monkeypatch):
    go(monkeypatch, "post", SPACE, "hi", "--identity", "bot")
    assert len(live) == 1


def test_copies_of_the_pure_helper_stay_identical():
    skills = pathlib.Path(__file__).resolve().parents[3]
    digests = {s: hashlib.sha256((skills / s / "scripts" / "_audience.py").read_bytes()).hexdigest()
               for s in ("asana-update", "google-chat-update")}
    assert len(set(digests.values())) == 1, digests
