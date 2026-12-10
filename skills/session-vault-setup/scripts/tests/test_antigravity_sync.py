"""Tests for sync-antigravity-transcripts-to-bq.py."""

import importlib.util
import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = os.path.join(
    os.path.dirname(__file__), "..", "sync-antigravity-transcripts-to-bq.py"
)


@pytest.fixture(scope="module")
def agy_sync(tmp_path_factory):
    """Load sync-antigravity-transcripts-to-bq.py as a module with an enabled scratch config."""
    cfg = tmp_path_factory.mktemp("cfg") / "cfg.json"
    cfg.write_text(
        json.dumps(
            {
                "gcp": {"personal_project": "example-project"},
                "logging": {"enabled": True, "redact_secrets": True},
            }
        )
    )
    saved = {k: os.environ.get(k) for k in ("SESSION_VAULT_CONFIG", "CLOUDSDK_CONFIG")}
    os.environ["SESSION_VAULT_CONFIG"] = str(cfg)
    try:
        spec = importlib.util.spec_from_file_location("agy_sync", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return mod


def test_normalize_model_slug(agy_sync):
    assert (
        agy_sync.normalize_model_slug("Gemini 4 Argon (Medium)")
        == "gemini-4-argon-medium"
    )
    assert agy_sync.normalize_model_slug("Gemini 3") == "gemini-3"
    assert agy_sync.normalize_model_slug("None") is None
    assert agy_sync.normalize_model_slug("") is None
    assert agy_sync.normalize_model_slug(None) is None


def test_extract_user_request(agy_sync):
    raw = (
        "<USER_REQUEST>\nFix the vault sync\n</USER_REQUEST>\n"
        "<ADDITIONAL_METADATA>\nThe current local time is: 2026-11-19T08:44:47+11:00.\n</ADDITIONAL_METADATA>\n"
        "<USER_SETTINGS_CHANGE>\nThe user changed setting `Model Selection` from None to Gemini 4 Argon (Medium).\n</USER_SETTINGS_CHANGE>"
    )
    assert agy_sync.extract_user_request(raw) == "Fix the vault sync"
    assert agy_sync.extract_user_request("Plain prompt") == "Plain prompt"


def test_load_conversation_metadata_and_parse(agy_sync, tmp_path):
    sid = "11111111-2222-3333-4444-555555555555"
    db_path = tmp_path / "conversation_summaries.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "CREATE TABLE conversation_summaries ("
        "conversation_id TEXT PRIMARY KEY, "
        "workspace_uris TEXT, "
        "parent_conversation_id TEXT, "
        "agent_name TEXT)"
    )
    conn.execute(
        "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?)",
        (
            sid,
            json.dumps(["file:///Users/you/Engineering/example-project"]),
            "",
            "",
        ),
    )
    conn.commit()
    conn.close()

    meta_map = agy_sync.load_conversation_metadata(tmp_path)
    assert sid in meta_map
    assert meta_map[sid]["project_dir"] == "/Users/you/Engineering/example-project"
    assert meta_map[sid]["is_sidechain"] is False

    log_dir = tmp_path / "brain" / sid / ".system_generated" / "logs"
    log_dir.mkdir(parents=True)
    transcript = log_dir / "transcript.jsonl"
    events = [
        {
            "step_index": 0,
            "source": "USER_EXPLICIT",
            "type": "USER_INPUT",
            "status": "DONE",
            "created_at": "2026-11-19T08:00:00Z",
            "content": (
                "<USER_REQUEST>\nHello world\n</USER_REQUEST>\n"
                "<USER_SETTINGS_CHANGE>\nThe user changed setting `Model Selection` from None to Gemini 4 Argon (Medium).\n</USER_SETTINGS_CHANGE>"
            ),
        },
        {
            "step_index": 1,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "created_at": "2026-11-19T08:00:05Z",
            "thinking": "Let me run a tool",
            "tool_calls": [{"name": "read_file", "args": {"Path": "/tmp/a"}}],
            "input_tokens": 1200,
            "output_tokens": 85,
            "cache_read_tokens": 900,
        },
        {
            "step_index": 2,
            "source": "MODEL",
            "type": "GENERIC",
            "status": "DONE",
            "created_at": "2026-11-19T08:00:06Z",
            "content": "File content with secret sk-ant-api03-1234567890abcdefghijklmno",
        },
        {
            "step_index": 3,
            "source": "MODEL",
            "type": "PLANNER_RESPONSE",
            "status": "DONE",
            "created_at": "2026-11-19T08:00:10Z",
            "content": "All done!",
            "input_tokens": 1400,
            "output_tokens": 40,
        },
    ]
    transcript.write_text("\n".join(json.dumps(e) for e in events) + "\n")

    parsed_sid, pdir, rows, total_valid = agy_sync.parse_antigravity_file(
        transcript, conv_meta=meta_map[sid], existing_uuids=set()
    )
    assert parsed_sid == sid
    assert pdir == "/Users/you/Engineering/example-project"
    assert total_valid == 4
    assert len(rows) == 4

    assert rows[0]["role"] == "user"
    assert rows[0]["content"] == "Hello world"
    assert rows[0]["model"] == "gemini-4-argon-medium"
    assert rows[0]["client"] == "antigravity"
    assert rows[0]["uuid"] == f"antigravity:{sid}:0"

    assert rows[1]["role"] == "assistant"
    assert rows[1]["tool_calls"].startswith("[")
    assert rows[1]["input_tokens"] == 1200
    assert rows[1]["output_tokens"] == 85
    assert rows[1]["cache_read_input_tokens"] == 900
    assert rows[1]["uuid"] == f"antigravity:{sid}:1"

    assert rows[2]["role"] == "tool"
    assert "[REDACTED-openai-anthropic]" in rows[2]["tool_results"]
    assert rows[2]["uuid"] == f"antigravity:{sid}:2"

    assert rows[3]["role"] == "assistant"
    assert rows[3]["content"] == "All done!"
    assert rows[3]["uuid"] == f"antigravity:{sid}:3"

    # Incremental deduplication: existing uuids for steps 0 and 1 are skipped, 2 and 3 kept
    _, _, tail_rows, total_valid_2 = agy_sync.parse_antigravity_file(
        transcript, conv_meta=meta_map[sid],
        existing_uuids={f"antigravity:{sid}:0", f"antigravity:{sid}:1"}
    )
    assert total_valid_2 == 4
    assert [r["uuid"] for r in tail_rows] == [
        f"antigravity:{sid}:2",
        f"antigravity:{sid}:3",
    ]


def test_cli_end_to_end_incremental_and_exclude(tmp_path):
    """Run sync-antigravity-transcripts-to-bq.py as a subprocess with a mock bq CLI."""
    sid_keep = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    sid_excl = "99999999-8888-7777-6666-555555555555"

    agy_home = tmp_path / "agy"
    for sid, pdir in [
        (sid_keep, "/Users/you/Engineering/example-project"),
        (sid_excl, "/Users/you/Private/secret-repo"),
    ]:
        ldir = agy_home / "brain" / sid / ".system_generated" / "logs"
        ldir.mkdir(parents=True)
        (ldir / "transcript.jsonl").write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "step_index": 0,
                            "source": "USER_EXPLICIT",
                            "type": "USER_INPUT",
                            "created_at": "2026-11-19T08:00:00Z",
                            "content": "<USER_REQUEST>\nPrompt 0\n</USER_REQUEST>",
                        }
                    ),
                    json.dumps(
                        {
                            "step_index": 1,
                            "source": "MODEL",
                            "type": "PLANNER_RESPONSE",
                            "created_at": "2026-11-19T08:00:02Z",
                            "content": "Reply 1",
                            "tool_calls": [
                                {"name": "read_file", "args": {"Path": pdir + "/a.py"}}
                            ],
                        }
                    ),
                ]
            )
            + "\n"
        )

    cfg_path = tmp_path / "session-vault-setup.config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "gcp": {"personal_project": "example-project"},
                "logging": {
                    "enabled": True,
                    "exclude_project_globs": ["*/Private/*"],
                },
            }
        )
    )

    loaded_file = tmp_path / "loaded.ndjson"
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    mock_bq = bin_dir / "bq"
    # Mock bq: query reports step 0 already in BQ for sid_keep; load copies the ndjson to loaded_file
    mock_bq.write_text(
        f"""#!/usr/bin/env bash
if [ "$1" = "query" ]; then
  printf 'session_id,uuids\\n{sid_keep},antigravity:{sid_keep}:0\\n__antigravity_end__,\\n'
  exit 0
fi
if [ "$1" = "load" ]; then
  cp "${{@: -1}}" "{loaded_file}"
  exit 0
fi
exit 1
"""
    )
    mock_bq.chmod(mock_bq.stat().st_mode | stat.S_IEXEC)

    env = os.environ.copy()
    env["SESSION_VAULT_CONFIG"] = str(cfg_path)
    env["ANTIGRAVITY_HOME"] = str(agy_home)
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"

    res = subprocess.run(
        [sys.executable, SCRIPT],
        env=env,
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr
    assert "Files processed: 1" in res.stdout
    assert "Files skipped (excluded project): 1" in res.stdout
    assert loaded_file.exists()

    uploaded = [
        json.loads(line)
        for line in loaded_file.read_text().splitlines()
        if line.strip()
    ]
    # Step 0 was already in BQ (uuid ...:0), so only step 1 of sid_keep should be uploaded!
    assert len(uploaded) == 1
    assert uploaded[0]["uuid"] == f"antigravity:{sid_keep}:1"
    assert uploaded[0]["project_dir"] == "/Users/you/Engineering/example-project"


def _write_session(agy_home, sid, steps):
    ldir = agy_home / "brain" / sid / ".system_generated" / "logs"
    ldir.mkdir(parents=True)
    lines = [
        json.dumps(
            {
                "step_index": n,
                "source": "USER_EXPLICIT",
                "type": "USER_INPUT",
                "created_at": "2026-11-19T08:00:%02dZ" % (n % 60),
                "content": "<USER_REQUEST>\nPrompt %d\n</USER_REQUEST>" % n,
            }
        )
        for n in steps
    ]
    (ldir / "transcript.jsonl").write_text("\n".join(lines) + "\n")


def _run_cli(tmp_path, bq_script, logging_extra=None, agy_home=None):
    cfg_path = tmp_path / "session-vault-setup.config.json"
    logging_cfg = {"enabled": True}
    logging_cfg.update(logging_extra or {})
    cfg_path.write_text(
        json.dumps({"gcp": {"personal_project": "example-project"}, "logging": logging_cfg})
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    mock_bq = bin_dir / "bq"
    mock_bq.write_text(bq_script)
    mock_bq.chmod(mock_bq.stat().st_mode | stat.S_IEXEC)
    env = os.environ.copy()
    env["SESSION_VAULT_CONFIG"] = str(cfg_path)
    env["ANTIGRAVITY_HOME"] = str(agy_home or tmp_path / "agy")
    env["PATH"] = f"{bin_dir}:{env.get('PATH', '')}"
    return subprocess.run(
        [sys.executable, SCRIPT], env=env, capture_output=True, text=True
    )


def test_bq_query_failure_warns_and_loads_nothing(tmp_path):
    """No dedup read means no load: loading blind would duplicate every step."""
    sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    _write_session(tmp_path / "agy", sid, [0, 1])
    calls = tmp_path / "calls.log"
    res = _run_cli(
        tmp_path,
        f"""#!/usr/bin/env bash
echo "$1" >> "{calls}"
echo "Access Denied" >&2
exit 1
""",
    )
    assert res.returncode == 1
    assert "WARNING" in res.stderr
    assert "Skipping the Antigravity sync" in res.stderr
    assert calls.read_text().split() == ["query"]  # never reached bq load


def test_bq_missing_warns_and_loads_nothing(tmp_path):
    sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    _write_session(tmp_path / "agy", sid, [0])
    cfg_path = tmp_path / "session-vault-setup.config.json"
    cfg_path.write_text(
        json.dumps({"gcp": {"personal_project": "example-project"}, "logging": {"enabled": True}})
    )
    empty_bin = tmp_path / "emptybin"
    empty_bin.mkdir()
    env = os.environ.copy()
    env["SESSION_VAULT_CONFIG"] = str(cfg_path)
    env["ANTIGRAVITY_HOME"] = str(tmp_path / "agy")
    env["PATH"] = str(empty_bin)
    res = subprocess.run([sys.executable, SCRIPT], env=env, capture_output=True, text=True)
    assert res.returncode == 1
    assert "WARNING" in res.stderr


def test_opt_out_is_a_clean_noop(tmp_path):
    sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    _write_session(tmp_path / "agy", sid, [0])
    calls = tmp_path / "calls.log"
    res = _run_cli(
        tmp_path,
        f"""#!/usr/bin/env bash
echo "$1" >> "{calls}"
exit 0
""",
        logging_extra={"antigravity": False},
    )
    assert res.returncode == 0
    assert not calls.exists()  # bq never called


def _steps(rows):
    return [int(r["uuid"].split(":")[2]) for r in rows]


def _uu(sid, steps):
    return {f"antigravity:{sid}:{n}" for n in steps}


def test_rerun_after_partial_load_sends_exactly_the_missing_steps(agy_sync, tmp_path):
    """Dedup is by the SET of loaded steps, so any hole is refilled, wherever it is.

    Holes the old MAX(step) checkpoint lost for good: a step rejected by bq load under
    --max_bad_records, a load that stopped part-way, and a step that appears late."""
    sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    _write_session(tmp_path, sid, [0, 3, 1, 2, 5, 4])
    path = tmp_path / "brain" / sid / ".system_generated" / "logs" / "transcript.jsonl"
    _, _, rows, total = agy_sync.parse_antigravity_file(path, existing_uuids=set())
    assert _steps(rows) == [0, 1, 2, 3, 4, 5] and total == 6

    # Vault holds 0, 2 and 5 (steps 1, 3, 4 were rejected or never loaded).
    _, _, rerun, _ = agy_sync.parse_antigravity_file(path, existing_uuids=_uu(sid, {0, 2, 5}))
    assert _steps(rerun) == [1, 3, 4]
    # Everything loaded: nothing to send.
    _, _, none, _ = agy_sync.parse_antigravity_file(path, existing_uuids=_uu(sid, range(6)))
    assert none == []


def test_identical_repeat_of_a_step_is_collapsed(agy_sync, tmp_path):
    sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    _write_session(tmp_path, sid, [0, 1, 1, 2])
    path = tmp_path / "brain" / sid / ".system_generated" / "logs" / "transcript.jsonl"
    _, _, rows, _ = agy_sync.parse_antigravity_file(path, existing_uuids=set())
    assert _steps(rows) == [0, 1, 2]


def test_conflicting_repeat_of_a_step_keeps_both_under_distinct_uuids(agy_sync, tmp_path, capsys):
    sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    ldir = tmp_path / "brain" / sid / ".system_generated" / "logs"
    ldir.mkdir(parents=True)

    def ev(text):
        return json.dumps({"step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT",
                           "created_at": "2026-11-19T08:00:01Z",
                           "content": "<USER_REQUEST>\n%s\n</USER_REQUEST>" % text})

    (ldir / "transcript.jsonl").write_text(ev("first") + "\n" + ev("second") + "\n")
    path = ldir / "transcript.jsonl"
    _, _, rows, _ = agy_sync.parse_antigravity_file(path, existing_uuids=set())
    assert [r["content"] for r in rows] == ["first", "second"]
    assert [r["uuid"] for r in rows] == [f"antigravity:{sid}:1", rows[1]["uuid"]]
    assert rows[1]["uuid"].startswith(f"antigravity:{sid}:1:") and len(rows[1]["uuid"]) > len(rows[0]["uuid"]) + 1
    assert "different content" in capsys.readouterr().err
    # A rerun with only the first loaded sends exactly the second.
    _, _, rerun, _ = agy_sync.parse_antigravity_file(path, existing_uuids={f"antigravity:{sid}:1"})
    assert [r["content"] for r in rerun] == ["second"]


def test_cli_partial_failure_then_rerun_fills_the_gaps(tmp_path):
    """End to end: the vault holds steps 0 and 2 of a session; the run sends 1 and 3."""
    sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    _write_session(tmp_path / "agy", sid, [0, 1, 2, 3])
    loaded = tmp_path / "loaded.ndjson"
    res = _run_cli(
        tmp_path,
        f"""#!/usr/bin/env bash
if [ "$1" = "query" ]; then
  printf 'session_id,uuids\\n{sid},"antigravity:{sid}:0,antigravity:{sid}:2"\\n__antigravity_end__,\\n'
  exit 0
fi
if [ "$1" = "load" ]; then
  cp "${{@: -1}}" "{loaded}"
  exit 0
fi
exit 1
""",
    )
    assert res.returncode == 0, res.stderr
    sent = [json.loads(line)["uuid"] for line in loaded.read_text().splitlines()]
    assert sent == [f"antigravity:{sid}:1", f"antigravity:{sid}:3"]


def test_unusable_event_does_not_use_up_its_step(agy_sync, tmp_path):
    """A timestamp-less event at step 1 must not hide the valid event that shares step 1."""
    sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    ldir = tmp_path / "brain" / sid / ".system_generated" / "logs"
    ldir.mkdir(parents=True)
    bad = {"step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT",
           "content": "<USER_REQUEST>\nno timestamp\n</USER_REQUEST>"}
    good = {"step_index": 1, "source": "USER_EXPLICIT", "type": "USER_INPUT",
            "created_at": "2026-11-19T08:00:01Z",
            "content": "<USER_REQUEST>\nvalid\n</USER_REQUEST>"}
    (ldir / "transcript.jsonl").write_text(json.dumps(bad) + "\n" + json.dumps(good) + "\n")
    _, _, rows, _ = agy_sync.parse_antigravity_file(ldir / "transcript.jsonl", existing_uuids=set())
    assert [r["content"] for r in rows] == ["valid"]


def test_bq_load_without_bad_record_tolerance(tmp_path):
    """A rejected record must fail the run loudly, never be dropped under a tolerance."""
    sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    _write_session(tmp_path / "agy", sid, [0])
    args_log = tmp_path / "args.log"
    res = _run_cli(
        tmp_path,
        f"""#!/usr/bin/env bash
if [ "$1" = "query" ]; then
  printf 'session_id,uuids\\n__antigravity_end__,\\n'
  exit 0
fi
echo "$@" >> "{args_log}"
echo "Error while reading data, bad record" >&2
exit 1
""",
    )
    assert res.returncode == 1
    assert "bq load failed" in res.stderr
    assert "--max_bad_records=0" in args_log.read_text()


def test_existing_uuids_handle_a_huge_session(tmp_path):
    """A session with tens of thousands of steps makes a CSV field over 128 KB."""
    sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    _write_session(tmp_path / "agy", sid, [0, 1])
    big = ",".join(f"antigravity:{sid}:{n}" for n in range(2600))
    other = "99999999-8888-7777-6666-555555555555"
    res = _run_cli(
        tmp_path,
        f"""#!/usr/bin/env bash
if [ "$1" = "query" ]; then
  printf 'session_id,uuids\\n{other},"{big}"\\n__antigravity_end__,\\n'
  exit 0
fi
exit 0
""",
    )
    assert res.returncode == 0, res.stderr
    assert "Vault already has 1 Antigravity sessions" in res.stdout


@pytest.mark.parametrize("stdout", ["", "Waiting on bqjob_r123 ... (0s) Current status: RUNNING\n",
                                    "session_id,uuids\n"])
def test_unusable_query_output_is_not_a_baseline(tmp_path, stdout):
    """Empty, status-only or end-marker-less output must load nothing."""
    sid = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
    _write_session(tmp_path / "agy", sid, [0])
    calls = tmp_path / "calls.log"
    out_file = tmp_path / "bq-stdout.txt"
    out_file.write_text(stdout)
    res = _run_cli(
        tmp_path,
        f"""#!/usr/bin/env bash
echo "$1" >> "{calls}"
if [ "$1" = "query" ]; then
  cat "{out_file}"
  exit 0
fi
exit 0
""",
    )
    assert res.returncode == 1
    assert "WARNING" in res.stderr
    assert calls.read_text().split() == ["query"]
