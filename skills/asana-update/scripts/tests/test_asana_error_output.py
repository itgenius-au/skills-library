import io
import json
import urllib.error
from email.message import Message

import pytest

import _asana

FAKE_TOKEN = "fake-asana-token"


def _raise_http_error(monkeypatch, raw: bytes):
    def urlopen(request, timeout=None):
        raise urllib.error.HTTPError(
            "https://example.test/resource", 400, "synthetic", Message(), io.BytesIO(raw)
        )

    monkeypatch.setattr(_asana.urllib.request, "urlopen", urlopen)


def test_json_error_prints_status_and_messages_only(monkeypatch, capsys):
    body = {
        "errors": [{"message": "name: Missing input", "help": "SENTINEL-SECRET",
                    "phrase": "SENTINEL-SECRET"}],
        "echo": "SENTINEL-SECRET",
    }
    _raise_http_error(monkeypatch, json.dumps(body).encode())

    with pytest.raises(urllib.error.HTTPError):
        _asana.request("GET", "/tasks/1", FAKE_TOKEN)

    err = capsys.readouterr().err
    assert "HTTP 400 GET /tasks/1" in err
    assert "name: Missing input" in err
    assert "SENTINEL-SECRET" not in err


def test_json_error_message_is_cut_to_300_characters(monkeypatch, capsys):
    body = {"errors": [{"message": "x" * 400}]}
    _raise_http_error(monkeypatch, json.dumps(body).encode())

    with pytest.raises(urllib.error.HTTPError):
        _asana.request("GET", "/tasks/1", FAKE_TOKEN)

    err = capsys.readouterr().err
    assert "x" * 300 in err
    assert "x" * 301 not in err


def test_json_error_message_masks_the_token(monkeypatch, capsys):
    body = {"errors": [{"message": "bad bearer " + FAKE_TOKEN}]}
    _raise_http_error(monkeypatch, json.dumps(body).encode())

    with pytest.raises(urllib.error.HTTPError):
        _asana.request("GET", "/tasks/1", FAKE_TOKEN)

    err = capsys.readouterr().err
    assert FAKE_TOKEN not in err
    assert "bad bearer [token]" in err


def test_token_straddling_the_300_character_cut_is_still_masked(monkeypatch, capsys):
    body = {"errors": [{"message": "y" * 290 + FAKE_TOKEN + "tail"}]}
    _raise_http_error(monkeypatch, json.dumps(body).encode())

    with pytest.raises(urllib.error.HTTPError):
        _asana.request("GET", "/tasks/1", FAKE_TOKEN)

    err = capsys.readouterr().err
    assert "fake-asana" not in err
    assert "y" * 290 + "[token]" in err


def test_non_string_message_is_not_printed(monkeypatch, capsys):
    body = {"errors": [{"message": {"echo": "SENTINEL-SECRET"}}, {"message": ["SENTINEL-SECRET"]}]}
    _raise_http_error(monkeypatch, json.dumps(body).encode())

    with pytest.raises(urllib.error.HTTPError):
        _asana.request("GET", "/tasks/1", FAKE_TOKEN)

    err = capsys.readouterr().err
    assert "HTTP 400 GET /tasks/1" in err
    assert "SENTINEL-SECRET" not in err


def test_non_json_error_body_is_never_printed(monkeypatch, capsys):
    _raise_http_error(monkeypatch, b"<html>SENTINEL-SECRET</html>")

    with pytest.raises(urllib.error.HTTPError):
        _asana.request("GET", "/tasks/1", FAKE_TOKEN)

    err = capsys.readouterr().err
    assert "HTTP 400 GET /tasks/1" in err
    assert "SENTINEL-SECRET" not in err
