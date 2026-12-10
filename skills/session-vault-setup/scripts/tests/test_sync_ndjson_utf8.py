"""The Codex and subagent syncers must write their BigQuery upload file as UTF-8.

Regression for the Windows default-encoding bug: a transcript containing a character such as a
check mark cannot be encoded in cp1252, so a NamedTemporaryFile opened with no encoding fails there.
The writer runs in a child interpreter with UTF-8 mode off and a non-UTF-8 locale to simulate it.
"""

import json
import os
import subprocess
import sys
import textwrap

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.abspath(os.path.join(HERE, ".."))

TEXT = "done ✓ café 日本語 \U0001f600"

CHILD = textwrap.dedent(
    """
    import importlib.util, json, sys
    path = sys.argv[1]
    spec = importlib.util.spec_from_file_location("mod", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    print(mod.write_ndjson([{"session_id": "s1", "content": json.loads(sys.argv[2])}]))
    """
)


def _run_child(script, tmp_path):
    cfg = tmp_path / "cfg.json"
    cfg.write_text(
        json.dumps(
            {
                "gcp": {"personal_project": "example-project"},
                "logging": {"enabled": True, "redact_secrets": True},
            }
        ),
        encoding="utf-8",
    )
    env = dict(os.environ)
    env.update(
        {
            "SESSION_VAULT_CONFIG": str(cfg),
            "PYTHONUTF8": "0",
            "PYTHONCOERCECLOCALE": "0",
            "LC_ALL": "C",
            "LANG": "C",
        }
    )
    env.pop("PYTHONIOENCODING", None)
    res = subprocess.run(
        [sys.executable, "-X", "utf8=0", "-c", CHILD, os.path.join(SCRIPTS, script), json.dumps(TEXT)],
        capture_output=True,
        env=env,
        cwd=str(tmp_path),
    )
    assert res.returncode == 0, res.stderr.decode("utf-8", "replace")
    return res.stdout.decode("utf-8", "replace").strip().splitlines()[-1]


def test_codex_write_ndjson_is_utf8(tmp_path):
    path = _run_child("sync-codex-transcripts-to-bq.py", tmp_path)
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    finally:
        os.unlink(path)
    row = json.loads(raw.decode("utf-8").splitlines()[0])
    assert row["content"] == TEXT
    assert TEXT.encode("utf-8") in raw


@pytest.mark.parametrize(
    "script", ["sync-codex-transcripts-to-bq.py", "sync-subagents-to-bq.py"]
)
def test_upload_tempfile_declares_utf8(script):
    # sync-subagents-to-bq.py writes inline in main(), so assert the open() call shape.
    with open(os.path.join(SCRIPTS, script), encoding="utf-8") as fh:
        lines = [ln for ln in fh.read().splitlines() if "NamedTemporaryFile(" in ln]
    assert lines
    for line in lines:
        assert 'encoding="utf-8"' in line, line
