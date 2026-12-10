"""Subprocess tests for lib/rows-filter.py."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
LIMIT = 65_536


def run_filter(rows, *args, env=None):
    payload = "".join(
        row if isinstance(row, str) else json.dumps(row, ensure_ascii=False) + "\n"
        for row in rows
    )
    return subprocess.run(
        [sys.executable, "lib/rows-filter.py", *map(str, args)],
        cwd=ROOT,
        input=payload,
        text=True,
        capture_output=True,
        check=False,
        env=env,
    )


def run_filter_bytes(payload, *args, env=None):
    return subprocess.run(
        [sys.executable, "lib/rows-filter.py", *map(str, args)],
        cwd=ROOT,
        input=payload,
        capture_output=True,
        check=False,
        env=env,
    )


def tool_row(blocks, line=1):
    return {
        "event_type": "tool_result",
        "tool_results": json.dumps(blocks, ensure_ascii=False),
        "_ln": line,
    }


def decode_one(result):
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert len(lines) == 1
    return json.loads(lines[0])


def decoded_blocks(row):
    return json.loads(row["tool_results"])


def encoded_size(blocks):
    return len(json.dumps(blocks, ensure_ascii=True).encode("ascii"))


def test_redacts_keys_after_decoded_newline_and_tab():
    key = "AIza" + "A" * 35
    blocks = [{"type": "tool_result", "content": f"before\n{key}\t{key}"}]

    output = decoded_blocks(decode_one(run_filter([tool_row(blocks)])))[0]["content"]

    assert key not in output
    assert output == "before\n[REDACTED-gcp-key]\t[REDACTED-gcp-key]"


def test_redacts_pem_before_truncation_can_split_it():
    pem = (
        "-----BEGIN RSA PRIVATE KEY-----\n"
        + "A" * 12_000
        + "\n-----END RSA PRIVATE KEY-----"
    )
    blocks = [{"type": "tool_result", "content": "p" * 55_000 + pem + "tail"}]

    output = decoded_blocks(decode_one(run_filter([tool_row(blocks)])))[0]["content"]

    assert "BEGIN RSA PRIVATE KEY" not in output
    assert "[REDACTED-private-key]" in output
    assert "[truncated" not in output


def test_bounds_emoji_under_ascii_escaped_measure():
    blocks = [{"type": "tool_result", "content": "😀" * 60_000}]

    result = decode_one(run_filter([tool_row(blocks)]))
    output_blocks = decoded_blocks(result)
    output_text = output_blocks[0]["content"]

    assert encoded_size(output_blocks) <= LIMIT
    match = re.search(r"\.\.\.\[truncated (\d+) chars\]$", output_text)
    assert match
    kept = len(output_text[: match.start()])
    assert kept + int(match.group(1)) == 60_000


def test_omits_trailing_blocks_when_structures_alone_overflow():
    blocks = [
        {
            "type": "tool_result",
            "tool_use_id": f"tool-{i:03d}",
            "content": [],
            "padding": "x" * 400,
        }
        for i in range(180)
    ]

    output = decoded_blocks(decode_one(run_filter([tool_row(blocks)])))

    assert encoded_size(output) <= LIMIT
    assert output[-1]["type"] == "truncated"
    assert output[-1]["omitted_blocks"] > 0
    kept = len(output) - 1
    assert output[:kept] == blocks[:kept]
    assert kept + output[-1]["omitted_blocks"] == len(blocks)


def test_short_text_markers_do_not_force_whole_blocks_to_be_omitted():
    blocks = [
        {
            "type": "tool_result",
            "content": [{"type": "text", "text": "x"} for _ in range(7)],
        }
        for _ in range(180)
    ]
    blocks.append({"type": "tool_result", "content": "a" * 30_000})

    output = decoded_blocks(decode_one(run_filter([tool_row(blocks)])))

    assert encoded_size(output) <= LIMIT
    assert len(output) == len(blocks)
    assert output[:180] == blocks[:180]
    assert output[-1]["content"].endswith("chars]")


def test_replaces_image_and_redacts_text_item():
    secret = "sk-" + "a" * 24
    blocks = [
        {
            "type": "tool_result",
            "content": [
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/png",
                        "data": "YWJjZA==",
                    },
                },
                {"type": "text", "text": f"token {secret}"},
            ],
        }
    ]

    output = decoded_blocks(decode_one(run_filter([tool_row(blocks)])))

    assert output[0]["content"][0] == {
        "type": "image",
        "omitted": True,
        "media_type": "image/png",
        "chars": 8,
    }
    assert output[0]["content"][1]["text"] == "token [REDACTED-openai-anthropic]"


def test_non_tool_content_and_tool_calls_are_redacted_and_other_text_is_preserved():
    secret = "sk-" + "b" * 24
    row = {
        "event_type": "assistant",
        "content": f"keep before {secret} after 😀",
        "tool_calls": json.dumps(
            [{"name": "shell", "input": {"command": f"echo {secret} safely"}}],
            ensure_ascii=False,
        ),
        "_ln": 9,
    }

    result = run_filter([row])
    output = decode_one(result)

    assert output["content"] == "keep before [REDACTED-openai-anthropic] after 😀"
    calls = json.loads(output["tool_calls"])
    assert calls[0]["input"]["command"] == "echo [REDACTED-openai-anthropic] safely"
    assert secret not in result.stdout
    assert "_ln" not in output
    assert "\\ud83d\\ude00" in result.stdout


def test_utf8_bytes_are_decoded_under_non_utf8_locale():
    locales = subprocess.run(
        ["locale", "-a"], text=True, capture_output=True, check=True
    ).stdout.splitlines()
    locale_name = next(
        (name for name in locales if name.lower() == "en_us.iso8859-1"),
        None,
    )
    if locale_name is None:
        pytest.skip("en_US.ISO8859-1 locale is unavailable")
    env = os.environ.copy()
    env.update({"LC_ALL": locale_name, "LANG": locale_name, "PYTHONUTF8": "0"})
    payload = b'{"content":"caf\xc3\xa9 \xf0\x9f\x98\x80"}\n'

    result = run_filter_bytes(payload, env=env)

    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert result.stdout == b'{"content":"caf\\u00e9 \\ud83d\\ude00"}\n'


def test_non_utf8_byte_in_content_is_preserved_as_an_ascii_surrogate_escape():
    result = run_filter_bytes(b'{"content":"before \xff after"}\n')

    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert result.stdout == b'{"content":"before \\udcff after"}\n'
    content = json.loads(result.stdout.decode("ascii"))["content"]
    assert content.encode("utf-8", errors="surrogateescape") == b"before \xff after"


@pytest.mark.parametrize(
    "tool_results",
    [
        "not json " + "sk-" + "c" * 24 + " " + "x" * 70_000,
        json.dumps({"token": "sk-" + "d" * 24, "padding": "x" * 70_000}),
    ],
    ids=["not-json", "json-object"],
)
def test_malformed_tool_results_are_redacted_and_capped(tool_results):
    row = {"event_type": "tool_result", "tool_results": tool_results}

    result = run_filter([row])
    output = decode_one(result)

    assert "sk-" + "c" * 24 not in output["tool_results"]
    assert "sk-" + "d" * 24 not in output["tool_results"]
    assert "[REDACTED-openai-anthropic]" in output["tool_results"]
    assert len(output["tool_results"].encode("utf-8", errors="surrogateescape")) <= LIMIT


def test_redaction_can_be_disabled_without_disabling_tool_result_cap():
    secret = "sk-" + "e" * 24
    blocks = [{"type": "tool_result", "content": secret + " " + "x" * 100_000}]
    env = os.environ.copy()
    env["VAULT_REDACT_SECRETS"] = "0"

    output = decoded_blocks(decode_one(run_filter([tool_row(blocks)], env=env)))

    assert secret in output[0]["content"]
    assert output[0]["content"].endswith("chars]")
    assert encoded_size(output) <= LIMIT


def test_plain_mode_non_json_line_is_redacted_and_written_through():
    secret = "sk-" + "f" * 24

    result = run_filter([f"prefix {secret} suffix\n"])

    assert result.returncode == 0, result.stderr
    assert result.stdout == "prefix [REDACTED-openai-anthropic] suffix\n"


def test_group_mode_manifest_cover_ranges_and_oversized_row(tmp_path):
    rows = [
        {"id": "a", "_ln": 1},
        {"id": "b", "_ln": 3},
        {"id": "large", "payload": "x" * 500, "_ln": 10},
        {"id": "d", "_ln": 20},
    ]
    group_dir = tmp_path / "groups"

    result = run_filter(
        rows,
        "--group-dir",
        group_dir,
        "--max-bytes",
        "200",
        "--max-rows",
        "2",
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
    assert b"\r" not in (group_dir / "groups.tsv").read_bytes()
    assert (group_dir / "groups.tsv").read_text().splitlines() == [
        "0\t2\t1\t3\t9",
        "1\t1\t10\t10\t19",
        "2\t1\t20\t20\tEND",
    ]
    assert [path.name for path in sorted(group_dir.glob("g*.ndjson"))] == [
        "g0000.ndjson",
        "g0001.ndjson",
        "g0002.ndjson",
    ]
    grouped = []
    for path in sorted(group_dir.glob("g*.ndjson")):
        grouped.extend(json.loads(line) for line in path.read_text().splitlines())
    assert [row["id"] for row in grouped] == ["a", "b", "large", "d"]
    assert all("_ln" not in row for row in grouped)
    assert (group_dir / "g0001.ndjson").stat().st_size > 200


def test_group_mode_splits_on_row_count_alone(tmp_path):
    rows = [
        {"id": "a", "_ln": 1},
        {"id": "b", "_ln": 2},
        {"id": "c", "_ln": 3},
    ]
    group_dir = tmp_path / "groups"

    result = run_filter(
        rows,
        "--group-dir",
        group_dir,
        "--max-bytes",
        "1000000",
        "--max-rows",
        "2",
    )

    assert result.returncode == 0, result.stderr
    assert (group_dir / "groups.tsv").read_text().splitlines() == [
        "0\t2\t1\t2\t2",
        "1\t1\t3\t3\tEND",
    ]
    assert [path.name for path in sorted(group_dir.glob("g*.ndjson"))] == [
        "g0000.ndjson",
        "g0001.ndjson",
    ]


@pytest.mark.parametrize(
    "rows",
    [
        [{"id": "missing"}],
        [{"id": "a", "_ln": 1}, {"id": "same", "_ln": 1}],
        [{"id": "a", "_ln": 2}, {"id": "lower", "_ln": 1}],
        [{"id": "zero", "_ln": 0}],
        [{"id": "bool", "_ln": True}],
    ],
)
def test_group_mode_rejects_missing_or_non_increasing_line_numbers(tmp_path, rows):
    group_dir = tmp_path / "groups"

    result = run_filter(rows, "--group-dir", group_dir)

    assert result.returncode != 0
    assert result.stdout == ""
    assert not group_dir.exists()


def test_group_mode_rejects_non_json_without_partial_files(tmp_path):
    good = json.dumps({"id": "good", "_ln": 1}) + "\n"
    group_dir = tmp_path / "groups"

    result = run_filter([good, "{bad json}\n"], "--group-dir", group_dir)

    assert result.returncode != 0
    assert result.stdout == ""
    assert not group_dir.exists()


def test_group_mode_rejects_an_existing_group_directory(tmp_path):
    group_dir = tmp_path / "groups"
    group_dir.mkdir()

    result = run_filter([{"id": "a", "_ln": 1}], "--group-dir", group_dir)

    assert result.returncode != 0
    assert result.stdout == ""
    assert list(group_dir.iterdir()) == []
