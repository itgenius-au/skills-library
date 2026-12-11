"""recover_report.py writes the recovered review as UTF-8, whatever encoding stdout starts with.

fable-exec.sh redirects its stdout to a file. On Windows that stdout defaults to cp1252, so
non-ASCII characters in the report crashed print() and the recovery was silently dropped.
PYTHONIOENCODING=cp1252 reproduces the same stdout behaviour on every OS (fable-exec.sh runs it
with -I, which ignores that variable, so the fix has to be in the script).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "recover_report.py"
REPORT = "MODEL: fable\nVerdict \u2192 clean \u2014 no findings \u2705"
SESSION = "123e4567-e89b-12d3-a456-426614174000"


def test_recovered_report_survives_a_cp1252_stdout(tmp_path):
    folder = tmp_path / "config" / "projects" / "C--some-repo"
    folder.mkdir(parents=True)
    record = {"type": "assistant", "message": {"content": [{"type": "text", "text": REPORT}]}}
    (folder / f"{SESSION}.jsonl").write_text(json.dumps(record) + "\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONUTF8"}
    env.update(CLAUDE_CONFIG_DIR=str(tmp_path / "config"), PYTHONIOENCODING="cp1252")
    out = tmp_path / "recovered.md"
    with open(out, "wb") as fh:
        result = subprocess.run(
            [sys.executable, str(SCRIPT), SESSION], stdout=fh, stderr=subprocess.PIPE, env=env, timeout=60
        )
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    assert out.read_bytes().decode("utf-8").replace("\r\n", "\n").strip() == REPORT
