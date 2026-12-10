#!/usr/bin/env python3
"""skip-bad-lines.py - blank out transcript lines that jq cannot read, so jq reads the rest.

Used by sync-transcripts-to-bq.sh and bq-log-response.sh. Reads a transcript (or a slice of one)
on stdin and writes it to stdout unchanged, except that a line jq cannot read as exactly ONE JSON
object (or null) is replaced by an empty line. One such line (broken JSON, or a bare string,
number, array or boolean) otherwise stops jq, and every later record is lost.

An empty line keeps every line number in place: the Stop hook's offset arithmetic and awk's NR
stay correct, and both awk ('$0 ~ /[^ \\t\\r]/') and `jq -n inputs` skip blank lines.

jq decides. Python clears the common case cheaply: a line it parses strictly (no NaN or Infinity)
as an object or null, with no duplicate key, no lone surrogate escape and nesting no deeper than
SAFE_DEPTH, is one jq also reads (jq 1.7 rejects a lone \\ud800 escape and nesting past 256).
Every other line costs one jq call, and only jq's answer blanks it.

Usage: skip-bad-lines.py [--base N] [--report FILE]
  --base N       add N to each reported line number (the Stop hook passes its offset)
  --report FILE  write one line per skipped line: "line=<n> bytes=<b> reason=<r>"
The report never holds line content. Exit 0 unless stdin or stdout fails.
"""
import json
import subprocess
import sys

SAFE_DEPTH = 200
JQ_PROGRAM = '[inputs] | length == 1 and (.[0] | type == "object" or type == "null")'


def _reject_constant(_name):
    raise ValueError("non-standard JSON constant")


def _unique_keys(pairs):
    # Python keeps only a duplicate key's last value, which hides what jq would reject.
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    return dict(pairs)


def _plain(value, depth=1):
    """True when no string holds a lone surrogate and nesting stays within SAFE_DEPTH."""
    if depth > SAFE_DEPTH:
        return False
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            return False
        return True
    if isinstance(value, dict):
        return all(_plain(k, depth) and _plain(v, depth + 1) for k, v in value.items())
    if isinstance(value, list):
        return all(_plain(v, depth + 1) for v in value)
    return True


def python_reads(raw):
    try:
        value = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant,
                           object_pairs_hook=_unique_keys)
        return (value is None or isinstance(value, dict)) and _plain(value)
    except Exception:  # includes RecursionError on very deep lines
        return False


def jq_reads(raw):
    try:
        rc = subprocess.run(["jq", "-ne", JQ_PROGRAM], input=raw + b"\n",
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            timeout=10).returncode
    except Exception:
        return True  # jq did not answer: keep the line, so the caller's own jq decides (and retries)
    return rc == 0


def reason(raw):
    try:
        value = json.loads(raw.decode("utf-8", "replace"))
    except Exception:
        return "not-json"
    return "json-" + {str: "string", int: "number", float: "number", list: "array",
                      bool: "boolean"}.get(type(value), type(value).__name__)


def main(argv):
    base, report_path = 0, None
    i = 0
    while i < len(argv):
        if argv[i] == "--base" and i + 1 < len(argv):
            base = int(argv[i + 1]); i += 2
        elif argv[i] == "--report" and i + 1 < len(argv):
            report_path = argv[i + 1]; i += 2
        else:
            sys.stderr.write("usage: skip-bad-lines.py [--base N] [--report FILE]\n")
            return 2
    out = sys.stdout.buffer
    report = open(report_path, "w", encoding="utf-8") if report_path else None
    try:
        for number, line in enumerate(sys.stdin.buffer, 1):
            body = line.rstrip(b"\n")
            ending = line[len(body):]
            if not body.strip(b" \t\r") or python_reads(body):
                out.write(line)
                continue
            if jq_reads(body):
                out.write(line)
                continue
            if report:
                # An unreadable last line with no newline is a write still in progress.
                why = "partial-last-line" if not ending else reason(body)
                report.write("line=%d bytes=%d reason=%s\n" % (base + number, len(body), why))
            out.write(ending)
    finally:
        if report:
            report.close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
