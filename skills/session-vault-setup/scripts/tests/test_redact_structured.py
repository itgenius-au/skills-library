"""Structure-aware redaction tests for vault tool fields."""

import json
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "lib"))

import redact  # noqa: E402


def _pattern_cases():
    """Return one runtime-built secret for every configured pattern."""
    return [
        (
            "private-key",
            "-----BEGIN "
            + "PRIVATE KEY-----\n"
            + "PRIVATE_BODY_123\n"
            + "-----END "
            + "PRIVATE KEY-----",
        ),
        ("gcp-key", "AIza" + "A" * 35),
        ("google-oauth", "ya29." + "b" * 30),
        ("aws-key", "AKIA" + "C" * 16),
        ("stripe-key", "sk_live_" + "d" * 24),
        ("openai-anthropic", "sk-ant-" + "e" * 30),
        ("github-pat", "github_pat_" + "F" * 42),
        ("github", "ghp_" + "G" * 40),
        ("slack", "xoxb-" + "H" * 20),
        ("bearer", "Bearer " + "I" * 28),
        ("meta-token", "EAA" + "J" * 30),
    ]


@pytest.mark.parametrize("kind,secret", _pattern_cases())
def test_positive_control_plain_content_is_redacted(kind, secret):
    row = {"content": "echo hi\n" + secret}

    output = json.loads(redact.redact_line(json.dumps(row)))

    assert secret not in output["content"]
    assert "[REDACTED-%s]" % kind in output["content"]


def test_serialized_tool_calls_key_after_newline_is_redacted():
    secret = "AIza" + "K" * 35
    tool_calls = json.dumps([{"input": {"command": "echo hi\n" + secret}}])

    output = json.loads(redact.redact_line(json.dumps({"tool_calls": tool_calls})))

    assert secret not in output["tool_calls"]
    assert json.loads(output["tool_calls"])[0]["input"]["command"].endswith(
        "[REDACTED-gcp-key]"
    )


def test_tool_result_content_text_is_redacted():
    secret = "github_pat_" + "L" * 42
    tool_results = json.dumps(
        [{"content": [{"type": "text", "text": "command output\n" + secret}]}]
    )

    output = json.loads(redact.redact_line(json.dumps({"tool_results": tool_results})))
    decoded = json.loads(output["tool_results"])

    assert secret not in output["tool_results"]
    assert decoded[0]["content"][0]["text"].endswith("[REDACTED-github-pat]")


def test_bare_array_item_and_custom_block_are_redacted():
    bare_secret = "AKIA" + "M" * 16
    block_secret = "sk_live_" + "n" * 24
    tool_results = json.dumps(
        [
            "bare output\n" + bare_secret,
            {"type": "error", "message": "failure\n" + block_secret},
        ]
    )

    output = json.loads(redact.redact_line(json.dumps({"tool_results": tool_results})))
    decoded = json.loads(output["tool_results"])

    assert bare_secret not in output["tool_results"]
    assert block_secret not in output["tool_results"]
    assert decoded[0].endswith("[REDACTED-aws-key]")
    assert decoded[1]["message"].endswith("[REDACTED-stripe-key]")


def test_key_in_json_text_string_after_newline_is_redacted():
    secret = "ya29." + "o" * 30
    nested_json = json.dumps({"command": "echo nested\n" + secret})
    tool_calls = json.dumps([{"input": nested_json}])

    output = json.loads(redact.redact_line(json.dumps({"tool_calls": tool_calls})))
    decoded = json.loads(output["tool_calls"])
    decoded_nested = json.loads(decoded[0]["input"])

    assert secret not in output["tool_calls"]
    assert decoded_nested["command"].endswith("[REDACTED-google-oauth]")


def test_codex_function_call_arguments_are_redacted():
    secret = "sk-ant-" + "p" * 30
    payload = {
        "type": "function_call",
        "name": "shell",
        "arguments": json.dumps({"cmd": "x\n" + secret}),
    }
    tool_calls = json.dumps(payload)

    output = json.loads(redact.redact_line(json.dumps({"tool_calls": tool_calls})))
    decoded = json.loads(output["tool_calls"])
    arguments = json.loads(decoded["arguments"])

    assert secret not in output["tool_calls"]
    assert arguments["cmd"].endswith("[REDACTED-openai-anthropic]")


def test_nested_json_bearer_with_escaped_slash_is_redacted():
    token = "Q" * 16 + "/" + "R" * 24
    nested_json = json.dumps({"authorization": "Bearer " + token}).replace("/", r"\/")
    tool_results = json.dumps([{"type": "text", "text": nested_json}])

    output = json.loads(redact.redact_line(json.dumps({"tool_results": tool_results})))
    decoded = json.loads(output["tool_results"])
    decoded_nested = json.loads(decoded[0]["text"])

    assert token not in output["tool_results"]
    assert decoded_nested["authorization"] == "[REDACTED-bearer]"


def _bearer_text_with_json_rounds(extra_rounds):
    token = "Q" * 16 + "/" + "R" * 24
    text = '{"authorization":"Bearer ' + token + '"}'
    text = text.replace("/", r"\/")
    for _ in range(extra_rounds):
        text = json.dumps(text).replace("/", r"\/")
    return text


@pytest.mark.parametrize("extra_rounds", [0, 1, 2])
def test_content_bearer_with_escaped_slash_is_fully_redacted(extra_rounds):
    escaped_text = _bearer_text_with_json_rounds(extra_rounds)
    content = "Response: " + escaped_text

    output = json.loads(redact.redact_line(json.dumps({"content": content})))

    assert "Q" * 16 not in output["content"]
    assert "R" * 24 not in output["content"]
    assert "[REDACTED-bearer]" in output["content"]


@pytest.mark.parametrize("extra_rounds", [0, 1, 2])
def test_tool_results_response_bearer_with_escaped_slash_is_fully_redacted(
    extra_rounds,
):
    response = "Response: " + _bearer_text_with_json_rounds(extra_rounds)
    tool_results = json.dumps([{"type": "text", "text": response}])

    output = json.loads(redact.redact_line(json.dumps({"tool_results": tool_results})))

    assert "Q" * 16 not in output["tool_results"]
    assert "R" * 24 not in output["tool_results"]
    assert "[REDACTED-bearer]" in output["tool_results"]


@pytest.mark.parametrize("extra_rounds", [0, 1, 2])
def test_codex_shell_arguments_bearer_with_escaped_slash_is_fully_redacted(
    extra_rounds,
):
    embedded_json = _bearer_text_with_json_rounds(extra_rounds)
    payload = {
        "type": "function_call",
        "name": "shell",
        "arguments": json.dumps({"cmd": "printf '%s' '" + embedded_json + "'"}),
    }
    tool_calls = json.dumps(payload)

    output = json.loads(redact.redact_line(json.dumps({"tool_calls": tool_calls})))

    assert "Q" * 16 not in output["tool_calls"]
    assert "R" * 24 not in output["tool_calls"]
    assert "[REDACTED-bearer]" in output["tool_calls"]


def _pem_cases():
    begin = "-----BEGIN " + "PRIVATE KEY-----"
    end = "-----END " + "PRIVATE KEY-----"
    return [
        (
            [begin + "\nTWO_BLOCK_BODY_A", "TWO_BLOCK_BODY_B\n" + end],
            ("TWO_BLOCK_BODY_A", "TWO_BLOCK_BODY_B"),
        ),
        (
            [begin, "THREE_BLOCK_BODY", end],
            ("THREE_BLOCK_BODY",),
        ),
        (
            [begin + "\nCUT_BODY_A", "CUT_BODY_B"],
            ("CUT_BODY_A", "CUT_BODY_B"),
        ),
    ]


@pytest.mark.parametrize("blocks,key_bodies", _pem_cases())
def test_split_or_cut_private_key_masks_all_body_and_preserves_shape(blocks, key_bodies):
    tool_results = json.dumps(blocks)

    output = json.loads(redact.redact_line(json.dumps({"tool_results": tool_results})))
    encoded = output["tool_results"]
    decoded = json.loads(encoded)

    for key_body in key_bodies:
        assert key_body not in encoded
    assert len(decoded) == len(blocks)
    assert "[REDACTED-private-key]" in encoded


def test_every_pattern_after_raw_json_escape_is_redacted_in_tool_results():
    cases = _pattern_cases()
    assert [kind for kind, _ in cases] == [kind for kind, _ in redact._PATTERNS]
    raw_tool_results = "".join("log\\n" + secret + "\n" for _, secret in cases)

    output = json.loads(
        redact.redact_line(json.dumps({"tool_results": raw_tool_results}))
    )["tool_results"]

    for kind, secret in cases:
        assert secret not in output
        assert "[REDACTED-%s]" % kind in output


def test_valid_fields_stay_valid_json_and_non_json_tool_calls_are_redacted():
    structured_secret = "ghp_" + "S" * 40
    raw_secret = "xoxb-" + "T" * 20
    row = {
        "tool_results": json.dumps([{"text": "result\n" + structured_secret}]),
        "tool_calls": "not json\\n" + raw_secret,
    }

    output = json.loads(redact.redact_line(json.dumps(row)))
    decoded_results = json.loads(output["tool_results"])

    assert structured_secret not in output["tool_results"]
    assert decoded_results[0]["text"].endswith("[REDACTED-github]")
    assert raw_secret not in output["tool_calls"]
    assert output["tool_calls"].endswith("[REDACTED-slack]")


def test_fields_without_a_secret_keep_their_exact_text():
    pretty = json.dumps({"a": 1, "b": [1, 2]}, indent=2)
    row = {
        "tool_results": json.dumps(
            [{"type": "tool_result", "content": pretty}], separators=(",", ":")
        ),
        "tool_calls": '[{"name":"Read","input":{"file_path":"/tmp/example.json"}}]',
    }
    output = json.loads(redact.redact_line(json.dumps(row)))
    assert output["tool_results"] == row["tool_results"]
    assert output["tool_calls"] == row["tool_calls"]


def test_never_masks_less_than_the_plain_text_scan():
    # The structured walk must only ADD coverage: every key the plain text scan masks in the raw
    # field must also be gone after redact_row, whatever the JSON shape (member names, duplicate
    # members, nested JSON text, mixed with a masked value).
    k1 = "sk-ant-" + "N" * 30
    k2 = "ghp_" + "V" * 40
    k3 = "AIza" + "K" * 35
    shapes = [
        json.dumps({k1: "x", "api_key": k2}),
        json.dumps([{"input": {"content": json.dumps({k1: 1, "token": k2})}}]),
        '{"a": "' + k1 + '", "a": "y", "b": "' + k2 + '"}',
        json.dumps({"nested": json.dumps({k3: json.dumps({k1: k2})})}),
        json.dumps({"k": [k1, {k2: k3}]}),
    ]
    for raw in shapes:
        plain = redact.redact_text(raw)
        masked_by_plain = [k for k in (k1, k2, k3) if k in raw and k not in plain]
        output = json.loads(
            redact.redact_line(json.dumps({"tool_calls": raw, "tool_results": raw}))
        )
        for field in ("tool_calls", "tool_results"):
            for key in masked_by_plain:
                assert key not in output[field], (field, raw)


def test_a_secret_hidden_by_a_duplicate_json_member_is_still_masked():
    # json.loads keeps only the last of two members with the same name, so a secret in the
    # first one is invisible to the structured walk. The text scan must still find it.
    key = "sk-ant-" + "D" * 30
    inner = '{"api_key": "' + key + '", "api_key": "placeholder"}'
    tool_calls = (
        '[{"name":"Write","input":{"content":' + json.dumps(inner) + "}}]"
    )
    outer_dup = '{"token": "' + key + '", "token": "x"}'
    row = {"tool_calls": tool_calls, "tool_results": outer_dup}

    output = json.loads(redact.redact_line(json.dumps(row)))

    assert key not in output["tool_calls"]
    assert key not in output["tool_results"]
    assert "[REDACTED-openai-anthropic]" in output["tool_calls"]
    assert "[REDACTED-openai-anthropic]" in output["tool_results"]
