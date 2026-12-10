"""Unit tests for lib/redact.py - high-confidence secret redaction before vault upload."""

import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "lib"))

import redact  # noqa: E402


def _content(line):
    return json.loads(line)["content"]


def test_redacts_google_api_key():
    line = json.dumps({"content": "key=AIzaSyA1234567890abcdefghijklmnopqrstuvw done"})
    out = redact.redact_line(line)
    assert "AIzaSy" not in out
    assert "[REDACTED-gcp-key]" in out


def test_redacts_aws_access_key():
    line = json.dumps({"content": "AKIAIOSFODNN7EXAMPLE in the env"})
    assert "AKIAIOSFODNN7EXAMPLE" not in redact.redact_line(line)


def test_redacts_openai_anthropic_key():
    line = json.dumps({"content": "export KEY=sk-ant-api03-abcdefghijABCDEFGHIJ"})
    out = redact.redact_line(line)
    assert "sk-ant-api03" not in out
    assert "[REDACTED-openai-anthropic]" in out


def test_redacts_secret_in_tool_calls():
    token = "abcdef0123456789ABCDEFxyz9"
    line = json.dumps({"tool_calls": "curl -H 'Authorization: Bearer %s'" % token})
    out = redact.redact_line(line)
    assert token not in out
    assert "[REDACTED-bearer]" in out


def test_redacts_stripe_secret_key():
    key = "sk_live_" + "abcdEFGH1234567890wxyzQRST"
    line = json.dumps({"content": "STRIPE_KEY=" + key + " here"})
    out = redact.redact_line(line)
    assert key not in out
    assert "[REDACTED-stripe-key]" in out


def test_redacts_github_pat_and_google_oauth():
    pat = "github_pat_" + "A" * 42
    oauth = "ya29." + "b" * 30
    out = redact.redact_line(json.dumps({"content": pat + " " + oauth}))
    assert "A" * 42 not in out
    assert "b" * 30 not in out


def test_redacts_asia_temp_key():
    line = json.dumps({"content": "ASIAIOSFODNN7EXAMPLE was issued"})
    assert "ASIAIOSFODNN7EXAMPLE" not in redact.redact_line(line)


def test_does_not_mangle_hyphenated_identifiers():
    # The classic over-redaction: 'sk-' inside a word must NOT match.
    for word in ("flask-sqlalchemy-migrate-utils", "task-notification-service", "risk-assessment"):
        assert redact.redact_text(word) == word


def test_redacts_private_key_block():
    pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIEabc123\n-----END RSA PRIVATE KEY-----"
    out = redact.redact_line(json.dumps({"content": "here: " + pem}))
    assert "MIIEabc123" not in out
    assert "[REDACTED-private-key]" in out


def test_redacts_large_private_key_body():
    # A big key (8192/16384-bit) body must still be masked - the ReDoS bound must not be so tight
    # that a real key escapes redaction.
    body = "\n".join("MIIB" + "a" * 60 for _ in range(120))  # ~7.3k chars, > any small bound
    pem = "-----BEGIN PRIVATE KEY-----\n" + body + "\n-----END PRIVATE KEY-----"
    out = redact.redact_text("secret:\n" + pem)
    assert "MIIB" not in out
    assert "[REDACTED-private-key]" in out


def test_preserves_normal_content():
    text = "just a normal sentence about deploying example-project to prod today"
    assert _content(redact.redact_line(json.dumps({"content": text}))) == text


def test_ids_are_not_touched():
    # A key-shaped session_id must NOT be mangled (ids are structural; mangling breaks joins).
    line = json.dumps({"session_id": "AIzaSyA1234567890abcdefghijklmnopqrstuvw", "content": "hi"})
    out = json.loads(redact.redact_line(line))
    assert out["session_id"].startswith("AIza")


def test_non_json_line_passes_through():
    assert redact.redact_line("not json at all") == "not json at all"


def test_empty_line_passes_through():
    assert redact.redact_line("") == ""


def test_bearer_needs_a_real_token():
    # Ordinary prose must not trip the bearer rule.
    text = "the bearer of bad news arrived"
    assert _content(redact.redact_line(json.dumps({"content": text}))) == text


META = "EAA" + "B" + "x9Zq7Lm2Kp4Ws8Vn3Rt6Yc1Hd5Gf0Jb" * 5 + "Qa"


def test_redacts_meta_token_in_text_and_json():
    out = redact.redact_line(json.dumps({"content": "token is " + META + " ok"}))
    assert META not in out and "EAA" not in out
    assert "[REDACTED-meta-token]" in out
    assert redact.redact_text('{"x": "' + META + '"}') == '{"x": "[REDACTED-meta-token]"}'


def test_meta_token_too_short_is_not_redacted():
    text = "EAA" + "a1B2c3D4e5F6g7H8i9J"  # EAA + 19 chars
    assert redact.redact_text(text) == text


def test_eaa_word_in_prose_is_untouched():
    assert redact.redact_text("the EAAST region is fine") == "the EAAST region is fine"


def test_meta_token_glued_to_a_word_char_is_not_matched():
    # The left boundary means "xEAA..." is mid-word, so it is not a key shape.
    text = "x" + META[:60]
    assert redact.redact_text(text) == text


def test_bearer_value_starting_eaa_is_masked_whole():
    # Meta runs after bearer, so a bearer value with an EAA head and a _ . + tail leaks no suffix.
    tail = "_part.two+three"
    out = redact.redact_text("Authorization: Bearer " + META + tail)
    assert META not in out and "part.two" not in out and "three" not in out
