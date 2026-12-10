"""Regression coverage for tool-result capture in both transcript row builders."""

import json
import subprocess
from collections import Counter
from pathlib import Path


TESTS_DIR = Path(__file__).resolve().parent
SCRIPTS_DIR = TESTS_DIR.parent
FIXTURE = TESTS_DIR / "fixtures" / "tool-result-session.jsonl"
SESSION_ID = "00000000-0000-4000-8000-000000000000"
PROJECT_DIR = "/tmp/example"
MACHINE = "test-machine"


def _decode_rows(result):
    return [json.loads(line) for line in result.stdout.splitlines()]


def _run_bulk_builder():
    result = subprocess.run(
        [
            "jq",
            "-c",
            "-n",
            "--arg",
            "sid",
            SESSION_ID,
            "--arg",
            "pdir",
            PROJECT_DIR,
            "--arg",
            "machine",
            MACHINE,
            "--arg",
            "first_ts",
            "2026-10-01T00:00:01.000Z",
            "-f",
            str(SCRIPTS_DIR / "lib" / "parse-transcript.jq"),
            str(FIXTURE),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return _decode_rows(result)


def _hook_builder_program():
    script = (SCRIPTS_DIR / "bq-log-response.sh").read_text()
    begin = script.index("# ROW-BUILDER-BEGIN") + len("# ROW-BUILDER-BEGIN")
    end = script.index("# ROW-BUILDER-END", begin)
    return script[begin:end]


def _run_hook_builder():
    result = subprocess.run(
        [
            "jq",
            "-c",
            "--arg",
            "sid",
            SESSION_ID,
            "--arg",
            "ts",
            "2026-10-01T00:00:00.000Z",
            "--arg",
            "pdir",
            PROJECT_DIR,
            "--arg",
            "client",
            "claude-code",
            "--arg",
            "machine",
            MACHINE,
            "--arg",
            "effort",
            "",
            _hook_builder_program(),
            str(FIXTURE),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return _decode_rows(result)


def _hook_row(timestamp, uuid, role, content, tool_calls=None, tool_results=None, model=None):
    row = {
        "session_id": SESSION_ID,
        "timestamp": timestamp,
        "uuid": uuid,
        "role": role,
        "content": content,
        "tool_calls": tool_calls,
        "tool_results": tool_results,
        "project_dir": PROJECT_DIR,
        "model": model,
        "client": "claude-code",
        "machine": MACHINE,
        "git_branch": None,
        "input_tokens": None,
        "output_tokens": None,
        "cache_creation_input_tokens": None,
        "cache_read_input_tokens": None,
        "stop_reason": None,
        "cc_version": None,
        "attribution_skill": None,
        "effort": None,
    }
    if role == "tool":
        row["event_type"] = "tool_result"
    return row


def test_both_builders_capture_complete_fixture():
    tool_call = [
        {
            "type": "tool_use",
            "id": "tool-1",
            "name": "Read",
            "input": {"file_path": "/tmp/example"},
        }
    ]
    string_result = [
        {"type": "tool_result", "tool_use_id": "tool-1", "content": "output text"}
    ]
    array_result = [
        {
            "type": "tool_result",
            "tool_use_id": "tool-2",
            "content": [
                {"type": "text", "text": "visual output"},
                {
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/png",
                        "data": "RkFLRQ==",
                    },
                },
            ],
        }
    ]
    compact = lambda value: json.dumps(value, separators=(",", ":"))

    expected_bulk = [
        {
            "session_id": SESSION_ID,
            "timestamp": "2026-10-01T00:00:01.000Z",
            "role": "user",
            "content": "Please inspect the example.",
            "tool_calls": None,
            "tool_results": None,
            "project_dir": PROJECT_DIR,
            "model": "",
            "client": None,
            "machine": MACHINE,
        },
        {
            "session_id": SESSION_ID,
            "timestamp": "2026-10-01T00:00:02.000Z",
            "role": "assistant",
            "content": "I will inspect it.",
            "tool_calls": compact(tool_call),
            "tool_results": None,
            "project_dir": PROJECT_DIR,
            "model": "",
            "client": None,
            "machine": MACHINE,
        },
        {
            "session_id": SESSION_ID,
            "timestamp": "2026-10-01T00:00:03.000Z",
            "role": "tool",
            "content": "",
            "tool_calls": None,
            "tool_results": compact(string_result),
            "project_dir": PROJECT_DIR,
            "model": "",
            "client": None,
            "machine": MACHINE,
            "event_type": "tool_result",
        },
        {
            "session_id": SESSION_ID,
            "timestamp": "2026-10-01T00:00:04.000Z",
            "role": "tool",
            "content": "",
            "tool_calls": None,
            "tool_results": compact(array_result),
            "project_dir": PROJECT_DIR,
            "model": "",
            "client": None,
            "machine": MACHINE,
            "event_type": "tool_result",
        },
        {
            "session_id": SESSION_ID,
            "timestamp": "2026-10-01T00:00:05.000Z",
            "role": "file-history-snapshot",
            "content": '{"trackedFileBackups":{}}',
            "tool_calls": None,
            "tool_results": None,
            "project_dir": PROJECT_DIR,
            "model": "",
            "client": None,
            "machine": MACHINE,
        },
        {
            "session_id": SESSION_ID,
            "timestamp": "2026-10-01T00:00:06.000Z",
            "role": "assistant",
            "content": "Inspection complete.",
            "tool_calls": None,
            "tool_results": None,
            "project_dir": PROJECT_DIR,
            "model": "",
            "client": None,
            "machine": MACHINE,
        },
    ]
    expected_hook = [
        _hook_row(
            "2026-10-01T00:00:01.000Z",
            "fixture-user",
            "user",
            "Please inspect the example.",
        ),
        _hook_row(
            "2026-10-01T00:00:02.000Z",
            "fixture-assistant",
            "assistant",
            "I will inspect it.",
            tool_calls=compact(tool_call),
            model="fixture-model",
        ),
        _hook_row(
            "2026-10-01T00:00:03.000Z",
            "fixture-tool-string",
            "tool",
            "",
            tool_results=compact(string_result),
        ),
        _hook_row(
            "2026-10-01T00:00:04.000Z",
            "fixture-tool-array",
            "tool",
            "",
            tool_results=compact(array_result),
        ),
        _hook_row(
            "2026-10-01T00:00:05.000Z",
            "fixture-progress",
            "progress",
            "Working",
        ),
        _hook_row(
            "2026-10-01T00:00:06.000Z",
            "fixture-final",
            "assistant",
            "Inspection complete.",
        ),
    ]

    bulk_rows = _run_bulk_builder()
    hook_rows = _run_hook_builder()

    assert bulk_rows == expected_bulk
    assert hook_rows == expected_hook
    assert Counter(row["role"] for row in bulk_rows) == Counter(
        {"user": 1, "assistant": 2, "tool": 2, "file-history-snapshot": 1}
    )
    assert Counter(row["role"] for row in hook_rows) == Counter(
        {"user": 1, "assistant": 2, "tool": 2, "progress": 1}
    )

    records = [json.loads(line) for line in FIXTURE.read_text().splitlines()]
    original_blocks = [
        [
            item
            for item in record["message"]["content"]
            if isinstance(item, dict) and item.get("type") == "tool_result"
        ]
        for record in records
        if isinstance(record.get("message", {}).get("content"), list)
        and any(
            isinstance(item, dict) and item.get("type") == "tool_result"
            for item in record["message"]["content"]
        )
    ]
    for rows in (bulk_rows, hook_rows):
        tool_rows = [row for row in rows if row["role"] == "tool"]
        assert len(tool_rows) == len(original_blocks)
        assert [json.loads(row["tool_results"]) for row in tool_rows] == original_blocks
        assert all("event_type" not in row for row in rows if row["role"] != "tool")

    bulk_tool_keys = {
        (row["timestamp"], row["role"], row["event_type"])
        for row in bulk_rows
        if row["role"] == "tool"
    }
    hook_tool_keys = {
        (row["timestamp"], row["role"], row["event_type"])
        for row in hook_rows
        if row["role"] == "tool"
    }
    assert bulk_tool_keys == hook_tool_keys
