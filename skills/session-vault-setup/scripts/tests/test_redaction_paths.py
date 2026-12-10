"""Integration coverage for redaction at every direct BigQuery upload path."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path


SCRIPTS = Path(__file__).resolve().parents[1]


def _make_env(tmp_path: Path, *, redact_secrets: bool = True) -> tuple[dict[str, str], Path, Path]:
    home = tmp_path / "home"
    home.mkdir()
    config = {
        "person": {"machine_name": "test-box"},
        "gcp": {"personal_project": "example-project"},
        "logging": {
            "enabled": True,
            "redact_secrets": redact_secrets,
            "antigravity": False,
            "gcloud_config_dir": str(tmp_path / "gcloud"),
            "offset_state_dir": str(tmp_path / "offsets"),
        },
    }
    config_path = tmp_path / "cfg.json"
    config_path.write_text(json.dumps(config), encoding="utf-8")

    capture = tmp_path / "loaded.ndjson"
    argv_log = tmp_path / "bq-argv.jsonl"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake_bq = bin_dir / "bq"
    fake_bq.write_text(
        """#!/usr/bin/env python3
import json
import os
from pathlib import Path
import shutil
import sys

args = sys.argv[1:]
with open(os.environ["BQ_ARGV_LOG"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps(args) + "\\n")
if "query" in args:
    print("session_id")
    raise SystemExit(0)
if "load" in args or "insert" in args:
    shutil.copyfile(Path(args[-1]), Path(os.environ["BQ_CAPTURE"]))
raise SystemExit(0)
""",
        encoding="utf-8",
    )
    fake_bq.chmod(0o755)

    env = os.environ.copy()
    env.update(
        {
            "HOME": str(home),
            "SESSION_VAULT_CONFIG": str(config_path),
            "PATH": str(bin_dir) + os.pathsep + env["PATH"],
            "BQ_CAPTURE": str(capture),
            "BQ_ARGV_LOG": str(argv_log),
            "VAULT_OS": "Linux",
        }
    )
    env.pop("VAULT_DRY_RUN", None)
    return env, capture, argv_log


def _run(command: list[str], env: dict[str, str], *, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        input=stdin,
        env=env,
        text=True,
        capture_output=True,
        timeout=30,
    )


def _calls(argv_log: Path) -> list[list[str]]:
    return [json.loads(line) for line in argv_log.read_text(encoding="utf-8").splitlines()]


def _call(argv_log: Path, operation: str) -> list[str]:
    return next(args for args in _calls(argv_log) if operation in args)


def _captured_rows(capture: Path) -> list[dict]:
    return [json.loads(line) for line in capture.read_text(encoding="utf-8").splitlines()]


def test_prompt_hook_redacts_and_sets_insert_id(tmp_path: Path) -> None:
    env, capture, argv_log = _make_env(tmp_path)
    secret = "sk-" + "A" * 30
    session_id = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
    payload = json.dumps(
        {
            "session_id": session_id,
            "prompt": "first line\n" + secret,
            "cwd": "/tmp/proj",
        }
    )

    result = _run(["bash", str(SCRIPTS / "bq-log-prompt.sh")], env, stdin=payload)

    assert result.returncode == 0, result.stderr
    uploaded = capture.read_text(encoding="utf-8")
    assert secret not in uploaded
    assert "[REDACTED-openai-anthropic]" in uploaded
    insert = _call(argv_log, "insert")
    assert "--ignore_unknown_values" in insert
    insert_ids = [arg for arg in insert if arg.startswith("--insert_id=")]
    assert len(insert_ids) == 1
    row_text = uploaded.rstrip("\n")
    expected_checksum = hashlib.sha256(row_text.encode("utf-8")).hexdigest()[:16]
    assert re.fullmatch(
        rf"--insert_id={re.escape(session_id)}_p_[0-9a-f]{{16}}", insert_ids[0]
    )
    assert insert_ids[0] == f"--insert_id={session_id}_p_{expected_checksum}"


def test_bulk_sync_redacts_structured_tool_call_and_sets_load_flag(tmp_path: Path) -> None:
    env, capture, argv_log = _make_env(tmp_path)
    secret = "AIza" + "A" * 35
    session_id = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
    transcript_dir = Path(env["HOME"]) / ".claude/projects/-tmp-proj"
    transcript_dir.mkdir(parents=True)
    event = {
        "type": "assistant",
        "timestamp": "2026-11-24T00:00:00.000Z",
        "message": {
            "role": "assistant",
            "content": [
                {
                    "type": "tool_use",
                    "name": "probe",
                    "input": {"value": "first line\n" + secret},
                }
            ],
        },
    }
    (transcript_dir / f"{session_id}.jsonl").write_text(
        json.dumps(event) + "\n", encoding="utf-8"
    )

    result = _run(["bash", str(SCRIPTS / "sync-transcripts-to-bq.sh")], env)

    assert result.returncode == 0, result.stderr
    uploaded = capture.read_text(encoding="utf-8")
    assert secret not in uploaded
    assert "[REDACTED-gcp-key]" in uploaded
    assert "--ignore_unknown_values" in _call(argv_log, "load")


def test_subagent_sync_redacts_tool_result_and_sets_load_flag(tmp_path: Path) -> None:
    env, capture, argv_log = _make_env(tmp_path)
    secret = "github_pat_" + "A" * 40
    parent_id = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
    transcript_dir = (
        Path(env["HOME"])
        / ".claude/projects/-tmp-proj"
        / parent_id
        / "subagents"
    )
    transcript_dir.mkdir(parents=True)
    event = {
        "sessionId": parent_id,
        "timestamp": "2026-11-24T00:00:00.000Z",
        "uuid": "subagent-event-1",
        "message": {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "content": [{"type": "text", "text": "result\n" + secret}],
                }
            ],
        },
    }
    (transcript_dir / "agent-probe.jsonl").write_text(
        json.dumps(event) + "\n", encoding="utf-8"
    )

    result = _run([sys.executable, str(SCRIPTS / "sync-subagents-to-bq.py")], env)

    assert result.returncode == 0, result.stderr
    uploaded = capture.read_text(encoding="utf-8")
    assert secret not in uploaded
    assert "[REDACTED-github-pat]" in uploaded
    assert "--ignore_unknown_values" in _call(argv_log, "load")


def test_codex_sync_redacts_nested_function_arguments_and_sets_load_flag(tmp_path: Path) -> None:
    env, capture, argv_log = _make_env(tmp_path)
    secret = "sk-ant-" + "A" * 30
    session_id = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"
    transcript_dir = Path(env["HOME"]) / ".codex/sessions/2026/11/24"
    transcript_dir.mkdir(parents=True)
    events = [
        {
            "type": "session_meta",
            "timestamp": "2026-11-24T00:00:00.000Z",
            "payload": {"id": session_id, "cwd": "/tmp/proj"},
        },
        {
            "type": "response_item",
            "timestamp": "2026-11-24T00:00:01.000Z",
            "payload": {
                "type": "function_call",
                "name": "probe",
                "arguments": json.dumps({"value": "first line\n" + secret}),
            },
        },
    ]
    (transcript_dir / f"rollout-{session_id}.jsonl").write_text(
        "".join(json.dumps(event) + "\n" for event in events), encoding="utf-8"
    )

    result = _run(
        [sys.executable, str(SCRIPTS / "sync-codex-transcripts-to-bq.py")], env
    )

    assert result.returncode == 0, result.stderr
    uploaded = capture.read_text(encoding="utf-8")
    assert secret not in uploaded
    assert "[REDACTED-openai-anthropic]" in uploaded
    assert "--ignore_unknown_values" in _call(argv_log, "load")


def test_bulk_sync_caps_tool_result_when_redaction_is_disabled(tmp_path: Path) -> None:
    env, capture, _ = _make_env(tmp_path, redact_secrets=False)
    session_id = "eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"
    transcript_dir = Path(env["HOME"]) / ".claude/projects/-tmp-proj"
    transcript_dir.mkdir(parents=True)
    event = {
        "type": "user",
        "timestamp": "2026-11-24T00:00:00.000Z",
        "message": {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "content": [{"type": "text", "text": "x" * 70_000}],
                }
            ],
        },
    }
    (transcript_dir / f"{session_id}.jsonl").write_text(
        json.dumps(event) + "\n", encoding="utf-8"
    )

    result = _run(["bash", str(SCRIPTS / "sync-transcripts-to-bq.sh")], env)

    assert result.returncode == 0, result.stderr
    [row] = _captured_rows(capture)
    assert row["event_type"] == "tool_result"
    assert len(row["tool_results"].encode("utf-8")) <= 65_536
