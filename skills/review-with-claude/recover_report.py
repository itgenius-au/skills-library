#!/usr/bin/env python3
"""Find the review a Fable leg wrote but did not end on.

    recover_report.py <session id>

`claude -p --output-format text` prints only the final message. A leg can write its full report, then
end on a short note (a host hook notice can cause this), and the report is lost from the output. It
is still in the session's transcript. This prints the longest assistant text in that transcript that
has a `MODEL:` line, the mark of a review report.

Exit 0: the report is on stdout. Exit 1: nothing to recover (no transcript, or no such text).
Exit 2: a bad session id. The caller keeps the run's own output on any exit other than 0.
"""

import json
import os
import re
import sys
from pathlib import Path


def transcript(session_id, root):
    """The transcript of this session, or None. Claude Code names the folder after the working folder."""
    return next(iter(sorted(Path(root).glob(f"*/{session_id}.jsonl"))), None)


def assistant_texts(path):
    with open(path, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict) or record.get("type") != "assistant":
                continue
            content = (record.get("message") or {}).get("content")
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
                    yield block["text"]


def report(path) -> str:
    found = [t for t in assistant_texts(path) if any(line.startswith("MODEL:") for line in t.splitlines())]
    return max(found, key=len, default="")


def main(argv) -> int:
    if len(argv) != 2 or not re.fullmatch(r"[0-9a-fA-F-]{36}", argv[1]):
        print("usage: recover_report.py <session id>", file=sys.stderr)
        return 2
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude") / "projects"
    path = transcript(argv[1], root)
    text = report(path) if path else ""
    if not text:
        return 1
    # UTF-8 whatever the locale: on Windows the redirected stdout is cp1252, and non-ASCII text in
    # the report crashed print(), which dropped the recovery. -I (as fable-exec.sh runs it) ignores
    # PYTHONIOENCODING, so the script sets it.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
