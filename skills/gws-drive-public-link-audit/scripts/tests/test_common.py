"""Tests for common.py: the key lookup, the HTTP layer and the token minting, with no network and no google-auth.

Google's packages are replaced by small stand-ins in sys.modules, and urllib.request.urlopen is stubbed.
"""
import argparse
import csv
import io
import json
import sys
import types
import urllib.error
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import audit  # noqa: E402
import common  # noqa: E402

SENT = "SENTINEL-UPSTREAM-TEXT-5520"


def args(key_file=None, admin=None):
    return argparse.Namespace(key_file=key_file, admin=admin)


@pytest.fixture
def key_file(tmp_path, monkeypatch):
    FakeGoogle(monkeypatch)  # Auth checks google-auth and the key when it is built
    path = tmp_path / "key.json"
    path.write_text("{}")  # the stand-in credentials never read it
    return str(path)


# ---- key lookup ----
def test_no_key_exits_2_with_the_setup_hint(monkeypatch, capsys):
    monkeypatch.delenv(common.KEY_ENV, raising=False)
    with pytest.raises(SystemExit) as e:
        common.Auth(args())
    err = capsys.readouterr().err
    assert e.value.code == 2 and "references/setup.md" in err and "--key-file" in err
    assert len(err.strip().splitlines()) == 1


def test_env_var_is_the_fallback(monkeypatch, key_file):
    monkeypatch.setenv(common.KEY_ENV, key_file)
    assert common.Auth(args()).key_file == key_file


def test_flag_wins_over_env_var(monkeypatch, tmp_path, key_file):
    other = tmp_path / "other.json"
    other.write_text("{}")
    monkeypatch.setenv(common.KEY_ENV, str(other))
    assert common.Auth(args(key_file=key_file)).key_file == key_file


def test_missing_key_file_exits_2(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv(common.KEY_ENV, raising=False)
    with pytest.raises(SystemExit) as e:
        common.Auth(args(key_file=str(tmp_path / "nope.json")))
    assert e.value.code == 2 and "references/setup.md" in capsys.readouterr().err


# ---- the HTTP layer ----
class Reply:
    def __init__(self, status, body=b""):
        self.status, self.body = status, body

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def stub_urlopen(monkeypatch, *replies):
    """Each urlopen call takes the next reply: a Reply, or an exception to raise. Returns the list of requests."""
    queue, seen = list(replies), []

    def fake(request, timeout=None):
        seen.append(request)
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    return seen


def http_error(code, body):
    return urllib.error.HTTPError("https://x.example.com/y", code, "msg", {}, io.BytesIO(body))


@pytest.fixture
def auth(key_file):
    return common.Auth(args(key_file=key_file))


def test_call_returns_the_json_body_on_200(monkeypatch, auth):
    stub_urlopen(monkeypatch, Reply(200, b'{"a": 1}'))
    assert auth.call("GET", "https://x.example.com/y", "tok") == (200, {"a": 1})


def test_call_on_http_error_returns_status_and_error_text(monkeypatch, auth):
    body = b'{"error": {"errors": [{"reason": "forbidden"}], "message": "' + SENT.encode() + b'"}}'
    stub_urlopen(monkeypatch, http_error(403, body))
    status, reply = auth.call("GET", "https://x.example.com/y", "tok")
    assert status == 403 and "forbidden" in reply["error_text"]
    text = common.http_text(status, reply)
    assert text == "HTTP 403 forbidden" and SENT not in text


def test_call_on_network_error_returns_status_0_without_raising(monkeypatch, auth):
    stub_urlopen(monkeypatch, urllib.error.URLError("connection refused"))
    status, reply = auth.call("GET", "https://x.example.com/y", "tok")
    assert status == 0 and "connection refused" in reply["error_text"]
    assert common.http_text(status, reply) == "network error"


def test_call_204_gives_an_empty_dict(monkeypatch, auth):
    stub_urlopen(monkeypatch, Reply(204, b""))
    assert auth.call("DELETE", "https://x.example.com/y", "tok") == (204, {})


def test_call_sends_the_bearer_token_and_json_body(monkeypatch, auth):
    seen = stub_urlopen(monkeypatch, Reply(200, b"{}"))
    auth.call("POST", "https://x.example.com/y", "tok", {"k": "v"})
    req = seen[0]
    assert req.get_method() == "POST" and req.get_header("Authorization") == "Bearer tok"
    assert json.loads(req.data) == {"k": "v"}


def test_pages_follows_next_page_token(monkeypatch, auth):
    seen = stub_urlopen(monkeypatch,
                        Reply(200, b'{"users": [1], "nextPageToken": "t2"}'),
                        Reply(200, b'{"users": [2]}'))
    assert auth.pages("https://x.example.com/users?maxResults=5", "tok", "users") == [1, 2]
    assert "pageToken=t2" in seen[1].full_url and "maxResults=5" in seen[1].full_url
    assert "pageToken" not in seen[0].full_url


def test_pages_object_without_the_key_is_an_empty_page(monkeypatch, auth):
    stub_urlopen(monkeypatch, Reply(200, b"{}"))
    assert auth.pages("https://x.example.com/users", "tok", "users") == []


def test_pages_raises_on_a_failed_later_page(monkeypatch, auth):
    stub_urlopen(monkeypatch,
                 Reply(200, b'{"users": [1], "nextPageToken": "t2"}'),
                 http_error(500, SENT.encode()))
    with pytest.raises(common.ApiError) as e:
        auth.pages("https://x.example.com/users", "tok", "users")
    assert "HTTP 500" in str(e.value) and SENT not in str(e.value)


def test_pages_raises_on_a_network_error(monkeypatch, auth):
    stub_urlopen(monkeypatch, urllib.error.URLError("down"))
    with pytest.raises(common.ApiError, match="network error"):
        auth.pages("https://x.example.com/users", "tok", "users")


@pytest.mark.parametrize("raw", [b"", b"  \n\t ", b"<html>oops</html>", b"[]", b'"text"'], ids=[
    "empty", "whitespace", "not-json", "json-array", "json-string"])
def test_pages_fails_closed_on_an_unreadable_200(monkeypatch, auth, raw):
    stub_urlopen(monkeypatch, Reply(200, raw))
    with pytest.raises(common.ApiError, match="not a JSON object"):
        auth.pages("https://x.example.com/users", "tok", "users")


def test_pages_raises_when_the_key_is_not_a_list(monkeypatch, auth):
    stub_urlopen(monkeypatch, Reply(200, b'{"users": "x"}'))
    with pytest.raises(common.ApiError):
        auth.pages("https://x.example.com/users", "tok", "users")


def test_tenant_audit_exits_1_not_0_when_the_users_reply_is_blank(monkeypatch, tmp_path, key_file):
    monkeypatch.setattr(common.Auth, "token", lambda self, scopes, subject=None: "tok")
    stub_urlopen(monkeypatch, Reply(200, b""))
    out = tmp_path / "out"
    monkeypatch.setattr(sys, "argv", ["audit.py", "--tenant-admin", "admin@example.com", "--admin", "admin@example.com",
                                      "--key-file", key_file, "--out", str(out)])
    with pytest.raises(SystemExit) as e:
        audit.main()
    assert e.value.code == 1
    assert "INCOMPLETE" in (out / "summary.md").read_text()
    with open(out / "audit.csv", newline="") as fh:
        assert list(csv.DictReader(fh)) == []


BAD_200 = [b"", b"  \n\t ", b"<html>oops</html>", b"[]"]
BAD_IDS = ["empty", "whitespace", "not-json", "json-array"]


@pytest.mark.parametrize("raw", BAD_200, ids=BAD_IDS)
def test_list_files_fails_closed_on_an_unreadable_200(monkeypatch, auth, raw):
    stub_urlopen(monkeypatch, Reply(200, raw))
    with pytest.raises(common.ApiError, match="not a JSON object"):
        common.list_files(auth, "tok", dict(q="x", fields="files(id)"))


@pytest.mark.parametrize("raw", BAD_200, ids=BAD_IDS)
def test_list_permissions_fails_closed_on_an_unreadable_200(monkeypatch, auth, raw):
    stub_urlopen(monkeypatch, Reply(200, raw))
    with pytest.raises(common.ApiError, match="not a JSON object"):
        common.list_permissions(auth, "tok", "F1")


def test_list_helpers_treat_an_object_without_the_key_as_an_empty_page(monkeypatch, auth):
    stub_urlopen(monkeypatch, Reply(200, b"{}"))
    assert common.list_files(auth, "tok", dict(q="x", fields="files(id)")) == []
    assert common.list_permissions(auth, "tok", "F1") == []


def _run_audit(monkeypatch, tmp_path, key_file, *argv):
    monkeypatch.setattr(common.Auth, "token", lambda self, scopes, subject=None: "tok")
    monkeypatch.setattr(sys, "argv", ["audit.py", "--key-file", key_file, "--out", str(tmp_path / "out"),
                                      "--workers", "1", *argv])
    with pytest.raises(SystemExit) as e:
        audit.main()
    return e.value.code


@pytest.mark.parametrize("raw", [b"", b"<html>oops</html>"], ids=["empty", "not-json"])
def test_audit_exits_1_when_files_list_replies_blank_or_not_json(monkeypatch, tmp_path, key_file, capsys, raw):
    stub_urlopen(monkeypatch, Reply(200, raw))
    assert _run_audit(monkeypatch, tmp_path, key_file, "--user", "u@example.com") == 1
    assert "FAIL u@example.com My Drive" in capsys.readouterr().out


@pytest.mark.parametrize("raw", [b"", b"<html>oops</html>"], ids=["empty", "not-json"])
def test_audit_exits_1_when_permissions_list_replies_blank_or_not_json(monkeypatch, tmp_path, key_file, capsys, raw):
    item = {"id": "S1", "name": "Shared.pdf", "driveId": "D1", "capabilities": {"canShare": True}}
    stub_urlopen(monkeypatch,
                 Reply(200, b'{"users": [{"primaryEmail": "u1@example.com"}]}'),
                 Reply(200, b'{"files": []}'),
                 Reply(200, json.dumps({"files": [item]}).encode()),
                 Reply(200, raw))
    assert _run_audit(monkeypatch, tmp_path, key_file, "--tenant-admin", "admin@example.com", "--admin",
                      "admin@example.com") == 1
    assert "permissions" in capsys.readouterr().out


# ---- token minting, with stand-in google packages ----
class FakeGoogle:
    def __init__(self, monkeypatch, refresh_error=None, with_requests=True, load_error=None, load_error_with_scopes_only=False):
        self.mints, self.loads, self.scopes, self.subjects = 0, 0, [], []
        fake = self
        exc = types.ModuleType("google.auth.exceptions")

        class GoogleAuthError(Exception):
            pass

        class TransportError(GoogleAuthError):
            pass

        class RefreshError(GoogleAuthError):
            pass

        exc.GoogleAuthError, exc.TransportError, exc.RefreshError = GoogleAuthError, TransportError, RefreshError

        class Credentials:
            token = None

            @classmethod
            def from_service_account_file(cls, path, scopes=None):
                if load_error is not None and (scopes is not None or not load_error_with_scopes_only):
                    raise load_error("SENTINEL key text")
                fake.loads += 1
                if scopes is not None:  # the setup probe loads without scopes; only mints are recorded
                    fake.scopes.append(list(scopes))
                return cls()

            def with_subject(self, subject):
                fake.subjects.append(subject)
                return self

            def refresh(self, request):
                if refresh_error is not None:
                    raise refresh_error(exc)
                fake.mints += 1
                self.token = f"token-{fake.mints}"

        sa = types.ModuleType("google.oauth2.service_account")
        sa.Credentials = Credentials
        transport = types.ModuleType("google.auth.transport.requests")
        transport.Request = lambda: object()
        mods = {"google": types.ModuleType("google"), "google.auth": types.ModuleType("google.auth"),
                "google.oauth2": types.ModuleType("google.oauth2"), "google.oauth2.service_account": sa,
                "google.auth.exceptions": exc, "google.auth.transport": types.ModuleType("google.auth.transport"),
                "google.auth.transport.requests": transport if with_requests else None}
        for name, mod in mods.items():
            monkeypatch.setitem(sys.modules, name, mod)


# ---- early setup check: exit 2 before any work ----
INSTALL = "google-auth is not installed: pip install google-auth requests"
KEY_BAD = "key file is not a usable service-account key"


def test_missing_google_auth_stops_with_exit_2_when_auth_is_built(monkeypatch, tmp_path, capsys):
    path = tmp_path / "key.json"
    path.write_text("{}")
    monkeypatch.setitem(sys.modules, "google", None)
    with pytest.raises(SystemExit) as e:
        common.Auth(args(key_file=str(path)))
    assert e.value.code == 2 and INSTALL in capsys.readouterr().err


def test_missing_requests_stops_with_exit_2_when_auth_is_built(monkeypatch, tmp_path, capsys):
    path = tmp_path / "key.json"
    path.write_text("{}")
    FakeGoogle(monkeypatch, with_requests=False)
    with pytest.raises(SystemExit) as e:
        common.Auth(args(key_file=str(path)))
    assert e.value.code == 2 and "the requests package is missing: pip install requests" in capsys.readouterr().err


@pytest.mark.parametrize("error", [ValueError, KeyError, AttributeError, TypeError], ids=lambda e: e.__name__)
def test_unusable_key_stops_with_exit_2_without_quoting_the_key(monkeypatch, tmp_path, capsys, error):
    path = tmp_path / "key.json"
    path.write_text("[]")
    FakeGoogle(monkeypatch, load_error=error)
    with pytest.raises(SystemExit) as e:
        common.Auth(args(key_file=str(path)))
    err = capsys.readouterr().err
    assert e.value.code == 2 and KEY_BAD in err and "SENTINEL" not in err


def test_audit_exits_2_before_any_api_call_when_google_auth_is_missing(monkeypatch, tmp_path, key_file, capsys):
    monkeypatch.setitem(sys.modules, "google.oauth2.service_account", None)
    seen = stub_urlopen(monkeypatch, Reply(200, b"{}"))
    monkeypatch.setattr(sys, "argv", ["audit.py", "--user", "u@example.com", "--key-file", key_file, "--out", str(tmp_path / "o")])
    with pytest.raises(SystemExit) as e:
        audit.main()
    assert e.value.code == 2 and seen == [] and INSTALL in capsys.readouterr().err


def test_fix_and_undo_dry_runs_need_no_key_and_no_google_auth(monkeypatch, tmp_path, capsys):
    import fix
    import undo
    monkeypatch.delenv(common.KEY_ENV, raising=False)
    monkeypatch.setitem(sys.modules, "google", None)
    csv_path, ids_path, log_path = tmp_path / "a.csv", tmp_path / "ids.txt", tmp_path / "undo.jsonl"
    with open(csv_path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=common.COLUMNS)
        w.writeheader()
        w.writerow({c: "" for c in common.COLUMNS} | dict(file_id="F1", permission_id="p1", link_type="anyone",
                                                           inherited="no", acted_as="u@example.com"))
    ids_path.write_text("F1\n")
    log_path.write_text(json.dumps(dict(event="intent", file_id="F1", permission_id="p1", type="anyone", role="reader",
                                        acted_as="u@example.com")) + "\n")
    for module, argv in ((fix, ["fix.py", "--csv", str(csv_path), "--ids-file", str(ids_path)]),
                         (undo, ["undo.py", "--log", str(log_path)])):
        monkeypatch.setattr(sys, "argv", argv)
        with pytest.raises(SystemExit) as e:
            module.main()
        assert e.value.code == 0
    assert "DRY RUN" in capsys.readouterr().out


def test_token_is_cached_per_scopes_and_subject(monkeypatch, auth):
    fake = FakeGoogle(monkeypatch)
    a = auth.token(["drive.metadata.readonly"], subject="a@example.com")
    assert auth.token(["drive.metadata.readonly"], subject="a@example.com") == a
    assert auth.token("drive.metadata.readonly", subject="a@example.com") == a  # a bare string is the same scopes
    assert fake.mints == 1
    auth.token(["drive.metadata.readonly"], subject="b@example.com")
    auth.token(["drive"], subject="a@example.com")
    assert fake.mints == 3


def test_scopes_are_sent_as_full_urls_and_the_default_subject_is_the_admin(monkeypatch, key_file):
    fake = FakeGoogle(monkeypatch)
    common.Auth(args(key_file=key_file, admin="admin@example.com")).token(["drive.metadata.readonly"])
    assert fake.scopes == [["https://www.googleapis.com/auth/drive.metadata.readonly"]]
    assert fake.subjects == ["admin@example.com"]


def test_missing_google_auth_gives_the_install_hint(monkeypatch, auth):
    monkeypatch.setitem(sys.modules, "google.oauth2.service_account", None)
    with pytest.raises(common.ApiError) as e:
        auth.token(["drive"], subject="a@example.com")
    assert str(e.value) == "google-auth is not installed: pip install google-auth requests"


def test_missing_requests_gives_its_own_hint(monkeypatch, auth):
    FakeGoogle(monkeypatch, with_requests=False)
    with pytest.raises(common.ApiError) as e:
        auth.token(["drive"], subject="a@example.com")
    assert str(e.value) == "the requests package is missing: pip install requests"


def test_transport_error_gives_the_network_message(monkeypatch, auth):
    FakeGoogle(monkeypatch, refresh_error=lambda exc: exc.TransportError(SENT))
    with pytest.raises(common.ApiError) as e:
        auth.token(["drive"], subject="a@example.com")
    assert str(e.value) == "token refresh failed: network error reaching Google"


def test_other_auth_error_gives_the_scope_hint_without_the_upstream_text(monkeypatch, auth):
    FakeGoogle(monkeypatch, refresh_error=lambda exc: exc.RefreshError(
        SENT, {"error": "unauthorized_client", "error_description": SENT}))
    with pytest.raises(common.ApiError) as e:
        auth.token(["drive"], subject="a@example.com")
    text = str(e.value)
    assert text.startswith("token refused (unauthorized_client): check the domain-wide delegation scopes")
    assert "references/setup.md" in text and SENT not in text


def test_auth_error_with_no_usable_reason_word_says_refused(monkeypatch, auth):
    FakeGoogle(monkeypatch, refresh_error=lambda exc: exc.RefreshError(SENT, {"error": "two words"}))
    with pytest.raises(common.ApiError) as e:
        auth.token(["drive"], subject="a@example.com")
    assert str(e.value).startswith("token refused (refused):") and SENT not in str(e.value)


def test_a_key_that_fails_to_load_at_mint_time_is_the_key_message(monkeypatch, auth):
    FakeGoogle(monkeypatch, load_error=TypeError, load_error_with_scopes_only=True)
    with pytest.raises(common.ApiError) as e:
        auth.token(["drive"], subject="a@example.com")
    assert KEY_BAD in str(e.value) and "SENTINEL" not in str(e.value)


@pytest.mark.parametrize("subject", [None, ""], ids=["none", "empty"])
def test_token_with_no_user_to_act_as_is_refused_not_minted_for_the_service_account(monkeypatch, auth, subject):
    fake = FakeGoogle(monkeypatch)
    with pytest.raises(common.ApiError, match="no user to act as"):
        auth.token(["drive"], subject=subject)
    assert fake.mints == 0


# ---- error text ----
def test_reason_word_allows_single_tokens_only():
    assert common._REASON_WORD.fullmatch("forbidden") and common._REASON_WORD.fullmatch("a.b_c-1")
    assert not common._REASON_WORD.fullmatch("two words")
    assert common.api_reason({"error": {"errors": [{"reason": "two words"}]}}) == ""
