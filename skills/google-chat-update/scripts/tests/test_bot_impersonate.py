#!/usr/bin/env python3
"""chat.bot_sa_impersonate: post as a bot by borrowing its service account (no key file).

The helper gets the caller's token from `gcloud auth print-access-token`, then calls the IAM
Credentials generateAccessToken API for the bot account with the chat.bot scope. gcloud and the
HTTP call are faked here (conftest blocks the real ones), so no test touches GCP.
"""
import importlib.util
import io
import json
import pathlib
import subprocess
import urllib.error

import pytest

MOD_PATH = pathlib.Path(__file__).resolve().parents[1] / "chat-post.py"
_spec = importlib.util.spec_from_file_location("chat_post_imp", MOD_PATH)
chat_post = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chat_post)

BOT = "acme-chat-bot@acme-chat.iam.gserviceaccount.com"
CALLER_TOKEN = "FAKE-CALLER-TOKEN-must-never-print"
BOT_TOKEN = "FAKE-BOT-TOKEN-must-never-print"
IAM_URL = ("https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/"
           f"{BOT}:generateAccessToken")


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def imp(monkeypatch):
    """Impersonate-only config; fake gcloud and the IAM call, and record what each was given."""
    rec = {"gcloud": [], "iam": [], "key_reads": []}
    monkeypatch.setattr(chat_post, "CHAT", {"bot_sa_impersonate": BOT,
                                            "gcloud_account": "runtime@p.iam.gserviceaccount.com"})
    monkeypatch.setattr(chat_post, "PERSON_EMAIL", "sam@example.com")
    monkeypatch.setattr(chat_post.shutil, "which", lambda name, *a, **k: "/usr/bin/gcloud")

    def fake_gcloud(cmd, text=None, stderr=None, **kw):
        rec["gcloud"].append(cmd)
        return CALLER_TOKEN + "\n"

    def fake_urlopen(req, timeout=None):
        rec["iam"].append({"url": req.full_url, "method": req.get_method(),
                           "auth": req.get_header("Authorization"),
                           "body": json.loads(req.data.decode())})
        return _Resp(json.dumps({"accessToken": BOT_TOKEN, "expireTime": "2026-11-08T07:00:00Z"}).encode())

    def no_key(*a, **k):
        rec["key_reads"].append(a)
        raise AssertionError("impersonation must not read a stored key")

    monkeypatch.setattr(chat_post.subprocess, "check_output", fake_gcloud)
    monkeypatch.setattr(chat_post.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(chat_post, "_load_sa_key", no_key)
    return rec


def _http_error(code, payload):
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    return urllib.error.HTTPError(IAM_URL, code, "err", {}, io.BytesIO(body))


# --- the happy path -----------------------------------------------------------

def test_impersonation_returns_the_bot_token_and_reads_no_key(imp):
    assert chat_post.bot_write_token() == BOT_TOKEN
    assert imp["key_reads"] == []


def test_caller_token_comes_from_gcloud_pinned_to_the_chat_account(imp):
    chat_post.bot_write_token()
    (cmd,) = imp["gcloud"]
    assert cmd[0] == "/usr/bin/gcloud" and cmd[1:3] == ["auth", "print-access-token"]
    assert "--account=runtime@p.iam.gserviceaccount.com" in cmd


def test_account_pin_falls_back_to_person_email_then_to_none(imp, monkeypatch):
    monkeypatch.setattr(chat_post, "CHAT", {"bot_sa_impersonate": BOT})
    chat_post.bot_write_token()
    assert "--account=sam@example.com" in imp["gcloud"][-1]
    monkeypatch.setattr(chat_post, "PERSON_EMAIL", "")
    chat_post.bot_write_token()
    assert not any(a.startswith("--account") for a in imp["gcloud"][-1])


def test_iam_call_asks_for_chat_bot_on_the_configured_account(imp):
    chat_post.bot_write_token()
    (call,) = imp["iam"]
    assert call["url"] == IAM_URL and call["method"] == "POST"
    assert call["auth"] == f"Bearer {CALLER_TOKEN}"   # stripped: no trailing newline
    assert call["body"] == {"scope": ["https://www.googleapis.com/auth/chat.bot"], "lifetime": "300s"}


def test_impersonation_wins_when_a_bot_key_is_also_set(imp, monkeypatch):
    monkeypatch.setattr(chat_post, "CHAT", {"bot_sa_impersonate": BOT, "bot_sa_secret": "acme-bot-key",
                                            "gcp_project": "p"})
    assert chat_post.bot_write_token() == BOT_TOKEN
    assert imp["key_reads"] == []


def test_empty_impersonate_key_keeps_the_stored_key_path(monkeypatch):
    seen = {}

    class Stop(Exception):
        pass

    def spy(secret, project=None):
        seen["secret"] = secret
        raise Stop()

    monkeypatch.setattr(chat_post, "CHAT", {"bot_sa_impersonate": "", "bot_sa_secret": "acme-bot-key"})
    monkeypatch.setattr(chat_post, "_load_sa_key", spy)
    with pytest.raises(Stop):
        chat_post.bot_write_token()
    assert seen == {"secret": "acme-bot-key"}


# --- every failure is one line, exit 2, and prints no token -------------------------------

def _fails(capsys, needle):
    with pytest.raises(SystemExit) as exc:
        chat_post.bot_write_token()
    assert exc.value.code == 2
    msg = str(exc.value)
    err = capsys.readouterr().err
    assert needle in msg and needle in err, (msg, err)
    assert CALLER_TOKEN not in msg + err and BOT_TOKEN not in msg + err
    assert "Traceback" not in err
    return msg


def test_gcloud_missing_is_a_setup_error(imp, monkeypatch, capsys):
    monkeypatch.setattr(chat_post.shutil, "which", lambda name, *a, **k: None)

    def missing(cmd, **kw):
        raise FileNotFoundError(cmd[0])

    monkeypatch.setattr(chat_post.subprocess, "check_output", missing)
    _fails(capsys, "gcloud is not installed")


def test_gcloud_not_logged_in_names_the_account_and_gcloud_error(imp, monkeypatch, capsys):
    def denied(cmd, **kw):
        raise subprocess.CalledProcessError(1, cmd, stderr="ERROR: (gcloud.auth.print-access-token) "
                                                              "You do not currently have an active account selected.\n")

    monkeypatch.setattr(chat_post.subprocess, "check_output", denied)
    msg = _fails(capsys, "runtime@p.iam.gserviceaccount.com")
    assert "active account selected" in msg and "gcloud auth login" in msg


def test_empty_gcloud_output_is_a_setup_error(imp, monkeypatch, capsys):
    monkeypatch.setattr(chat_post.subprocess, "check_output", lambda cmd, **kw: "\n")
    _fails(capsys, "printed no token")


def test_missing_token_creator_grant_names_the_role_and_the_delay(imp, monkeypatch, capsys):
    def forbidden(req, timeout=None):
        raise _http_error(403, {"error": {"code": 403, "status": "PERMISSION_DENIED",
                                          "message": "Permission 'iam.serviceAccounts.getAccessToken' denied"}})

    monkeypatch.setattr(chat_post.urllib.request, "urlopen", forbidden)
    msg = _fails(capsys, "roles/iam.serviceAccountTokenCreator")
    assert BOT in msg and "minutes" in msg


def test_disabled_iam_credentials_api_names_the_api(imp, monkeypatch, capsys):
    def disabled(req, timeout=None):
        raise _http_error(403, {"error": {"code": 403, "status": "PERMISSION_DENIED", "message":
                                          "IAM Service Account Credentials API has not been used in project 123 "
                                          "before or it is disabled.",
                                          "details": [{"reason": "SERVICE_DISABLED"}]}})

    monkeypatch.setattr(chat_post.urllib.request, "urlopen", disabled)
    _fails(capsys, "iamcredentials.googleapis.com")


def test_an_error_body_that_echoes_the_caller_token_is_redacted(imp, monkeypatch, capsys):
    def echo(req, timeout=None):
        raise _http_error(400, f"bad request, header was Bearer {CALLER_TOKEN}".encode())

    monkeypatch.setattr(chat_post.urllib.request, "urlopen", echo)
    _fails(capsys, "HTTP 400")


def test_a_non_json_error_body_is_not_printed(imp, monkeypatch, capsys):
    def gateway(req, timeout=None):
        raise _http_error(502, b"<html>proxy said CANARY-IAM-4417</html>")

    monkeypatch.setattr(chat_post.urllib.request, "urlopen", gateway)
    msg = _fails(capsys, "HTTP 502: no API error detail")
    assert "CANARY-IAM-4417" not in msg


def test_network_error_is_a_setup_error(imp, monkeypatch, capsys):
    def down(req, timeout=None):
        raise urllib.error.URLError("timed out")

    monkeypatch.setattr(chat_post.urllib.request, "urlopen", down)
    _fails(capsys, "could not reach")


def test_a_timeout_from_urlopen_is_a_setup_error(imp, monkeypatch, capsys):
    def stalls(req, timeout=None):
        raise TimeoutError("The read operation timed out")   # not wrapped in URLError by urllib

    monkeypatch.setattr(chat_post.urllib.request, "urlopen", stalls)
    _fails(capsys, "could not reach")


def test_a_reply_cut_off_while_reading_is_a_setup_error(imp, monkeypatch, capsys):
    import http.client

    class CutOff(_Resp):
        def read(self, *a):
            raise http.client.IncompleteRead(b"{", 40)

    monkeypatch.setattr(chat_post.urllib.request, "urlopen", lambda req, timeout=None: CutOff(b""))
    _fails(capsys, "could not reach")


def test_a_bad_account_value_is_a_setup_error_not_a_traceback(imp, monkeypatch, capsys):
    import http.client

    def invalid(req, timeout=None):
        raise http.client.InvalidURL("URL can't contain control characters")

    monkeypatch.setattr(chat_post.urllib.request, "urlopen", invalid)
    _fails(capsys, "could not reach")


def test_a_reply_without_an_access_token_is_a_setup_error(imp, monkeypatch, capsys):
    monkeypatch.setattr(chat_post.urllib.request, "urlopen", lambda req, timeout=None: _Resp(b'{"expireTime":"x"}'))
    _fails(capsys, "no access token")


# --- sender check remedy ------------------------------------------------------------

def test_wrong_sender_remedy_names_the_impersonate_key(monkeypatch, capsys):
    monkeypatch.setattr(chat_post, "CHAT", {"bot_sa_impersonate": BOT, "bot_user_id": "users/1"})
    resp = {"name": "spaces/x/messages/y", "sender": {"name": "users/9", "displayName": "Other"}}
    with pytest.raises(SystemExit):
        chat_post._verify_sender(resp, "bot")
    assert "chat.bot_sa_impersonate" in capsys.readouterr().err
