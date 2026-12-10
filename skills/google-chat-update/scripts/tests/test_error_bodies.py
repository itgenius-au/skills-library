#!/usr/bin/env python3
"""Error messages carry the API's own status and message, never a raw upstream body or the full text of
an OAuth exception: a gateway page or a token endpoint response can echo a submitted value or a header.
No network: urlopen is stubbed."""
import importlib.util
import io
import json
import pathlib
import urllib.error

import pytest

MOD_PATH = pathlib.Path(__file__).resolve().parents[1] / "chat-post.py"
_spec = importlib.util.spec_from_file_location("chat_post", MOD_PATH)
chat_post = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(chat_post)

CANARY = "CANARY-BODY-7731"
GOOGLE_403 = {"error": {"code": 403, "status": "PERMISSION_DENIED",
                        "message": "The caller does not have permission"}}


@pytest.mark.parametrize("raw, want", [
    (json.dumps(GOOGLE_403), "PERMISSION_DENIED: The caller does not have permission"),
    (json.dumps({"error": {"message": "only a message"}}), "only a message"),
    (f"<html><body>Bad gateway {CANARY}</body></html>", ""),
    (json.dumps({"error": f"a string {CANARY}"}), ""),
    (json.dumps([CANARY]), ""),
    (json.dumps({"error": {"status": f"x {CANARY}", "message": {"token": CANARY}}}), ""),
    (json.dumps({"error": {"status": CANARY, "message": "rejected"}}), "rejected"),
    ("", ""),
])
def test_api_error_detail_reads_only_a_google_error(raw, want):
    assert chat_post.api_error_detail(raw) == want


def test_api_error_detail_masks_a_token_the_message_echoes():
    raw = json.dumps({"error": {"status": "INVALID_ARGUMENT", "message": "bad header Bearer TOK-ECHO-1"}})
    got = chat_post.api_error_detail(raw, "TOK-ECHO-1")
    assert "TOK-ECHO-1" not in got and "[token]" in got and got.startswith("INVALID_ARGUMENT: ")


def test_oauth_error_code_never_returns_the_response_text():
    from google.auth.exceptions import RefreshError
    with_dict = RefreshError("invalid_grant: " + CANARY, {"error": "invalid_grant", "error_description": CANARY})
    assert chat_post.oauth_error_code(with_dict) == "invalid_grant"
    assert chat_post.oauth_error_code(RefreshError("unauthorized_client: " + CANARY)) == "unauthorized_client"
    assert chat_post.oauth_error_code(RefreshError(f"Unable to refresh {CANARY}")) == "RefreshError"
    assert chat_post.oauth_error_code(RefreshError()) == "RefreshError"


def _fail_with(monkeypatch, code, body):
    def fail(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, code, "x", {}, io.BytesIO(body))
    monkeypatch.setattr(chat_post.urllib.request, "urlopen", fail)


def test_http_prints_the_status_and_no_body_for_a_gateway_page(monkeypatch, capsys):
    _fail_with(monkeypatch, 502, f"<html>upstream said {CANARY}\nsecond line</html>".encode())
    with pytest.raises(SystemExit):
        chat_post._http("GET", "https://chat.googleapis.com/v1/spaces", "TOK")
    err = capsys.readouterr().err
    assert CANARY not in err and "second line" not in err
    assert err.strip() == "HTTP 502: no API error detail (body not shown)"


def test_http_prints_the_google_status_and_message(monkeypatch, capsys):
    _fail_with(monkeypatch, 403, json.dumps(GOOGLE_403).encode())
    with pytest.raises(SystemExit):
        chat_post._http("GET", "https://chat.googleapis.com/v1/spaces", "TOK")
    assert capsys.readouterr().err.strip() == "HTTP 403: PERMISSION_DENIED: The caller does not have permission"


def test_http_masks_a_token_that_the_api_message_echoes(monkeypatch, capsys):
    body = {"error": {"status": "INVALID_ARGUMENT", "message": "bad header Bearer TOK-ECHO-2"}}
    _fail_with(monkeypatch, 400, json.dumps(body).encode())
    with pytest.raises(SystemExit):
        chat_post._http("GET", "https://chat.googleapis.com/v1/spaces", "TOK-ECHO-2")
    err = capsys.readouterr().err
    assert "TOK-ECHO-2" not in err and "[token]" in err


def test_deeply_nested_json_gives_the_one_line_message(monkeypatch, capsys):
    nested = "[" * 100000 + "]" * 100000  # json.loads raises RecursionError, not ValueError
    assert chat_post.api_error_detail(nested) == ""
    _fail_with(monkeypatch, 502, nested.encode())
    with pytest.raises(SystemExit):
        chat_post._http("GET", "https://chat.googleapis.com/v1/spaces", "TOK")
    assert capsys.readouterr().err.strip() == "HTTP 502: no API error detail (body not shown)"


def test_http_prints_no_reason_phrase(monkeypatch, capsys):
    def fail(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 502, f"Bad {CANARY}", {}, io.BytesIO(b""))
    monkeypatch.setattr(chat_post.urllib.request, "urlopen", fail)
    with pytest.raises(SystemExit):
        chat_post._http("GET", "https://chat.googleapis.com/v1/spaces", "TOK")
    assert CANARY not in capsys.readouterr().err
