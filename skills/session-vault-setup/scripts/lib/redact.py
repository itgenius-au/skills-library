#!/usr/bin/env python3
"""Redact high-confidence secrets from vault rows before upload.

Reads NDJSON on stdin, writes NDJSON on stdout, masking secrets in the free-text fields
(content / tool_calls / tool_results). Structural fields (ids, timestamps, project_dir) are left
alone so joins and grouping keep working. HIGH-CONFIDENCE patterns only (known key prefixes,
PEM private-key blocks, bearer tokens) so ordinary transcript prose is not mangled - over-redaction
would lower the vault's value. Stdlib only, so it runs on any machine's python3 (like _vault.py).

Used by sync-transcripts-to-bq.sh: the batch NDJSON is piped through this before `bq load`.
"""

import json
import re
import sys

# (kind, compiled pattern). Ordered; each match becomes [REDACTED-<kind>]. The left boundary stops
# key prefixes matching mid-word (e.g. "sk-" inside "task-...") while allowing them after a JSON
# escape. The body of the private-key match is BOUNDED (not an unbounded lazy .*?) so a stream of
# BEGIN markers with no END cannot make it scan the whole suffix repeatedly (ReDoS).
_PATTERNS = [
    # Bound the body so a stream of BEGIN markers with no END cannot re-scan the whole suffix
    # (ReDoS), but keep it large enough for a real key body (a 16384-bit RSA PEM is ~12k chars).
    ("private-key", re.compile(
        r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----[\s\S]{0,20000}?-----END [A-Z0-9 ]{0,40}PRIVATE KEY-----")),
    ("gcp-key", re.compile(r'(?:(?<![A-Za-z0-9])|(?<=\\[nrt"\\]))AIza[0-9A-Za-z_\-]{35}')),
    ("google-oauth", re.compile(r'(?:(?<![A-Za-z0-9])|(?<=\\[nrt"\\]))ya29\.[0-9A-Za-z_\-]{20,}')),
    ("aws-key", re.compile(r'(?:(?<![A-Za-z0-9])|(?<=\\[nrt"\\]))(?:AKIA|ASIA)[0-9A-Z]{16}')),
    ("stripe-key", re.compile(r'(?:(?<![A-Za-z0-9])|(?<=\\[nrt"\\]))(?:sk|rk|pk)_(?:live|test)_[0-9A-Za-z]{16,}')),
    ("openai-anthropic", re.compile(r'(?:(?<![A-Za-z0-9])|(?<=\\[nrt"\\]))sk-(?:ant-)?[A-Za-z0-9_\-]{20,}')),
    ("github-pat", re.compile(r'(?:(?<![A-Za-z0-9])|(?<=\\[nrt"\\]))github_pat_[0-9A-Za-z_]{40,}')),
    ("github", re.compile(r'(?:(?<![A-Za-z0-9])|(?<=\\[nrt"\\]))gh[pousr]_[A-Za-z0-9]{36,}')),
    ("slack", re.compile(r'(?:(?<![A-Za-z0-9])|(?<=\\[nrt"\\]))xox[baprs]-[A-Za-z0-9\-]{10,}')),
    # Bearer tokens are base64/base64url: include + / _ ~ . = and -.
    ("bearer", re.compile(r"(?i)bearer\s+(?:[A-Za-z0-9._~+/\-]|\\+/){20,}={0,2}")),
    # Meta (Facebook/Instagram Graph API) access tokens: long base62 starting EAA.
    # After bearer: a bearer value that starts EAA must be masked whole by the bearer rule.
    ("meta-token", re.compile(r'(?:(?<![A-Za-z0-9])|(?<=\\[nrt"\\]))EAA[A-Za-z0-9]{20,}')),
]

_FIELDS = ("content", "tool_calls", "tool_results")
_STRUCTURED_FIELDS = ("tool_calls", "tool_results")
_PRIVATE_KEY_BEGIN = re.compile(r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY-----")
_PRIVATE_KEY_END = re.compile(r"-----END [A-Z0-9 ]{0,40}PRIVATE KEY-----")
_PRIVATE_KEY_MARKER = "[REDACTED-private-key]"
_MAX_NESTED_JSON_DEPTH = 3


def redact_text(s):
    """Mask every high-confidence secret in a string. Non-strings pass through."""
    if not isinstance(s, str):
        return s
    for kind, pat in _PATTERNS:
        s = pat.sub("[REDACTED-%s]" % kind, s)
    return s


def _redact_field_text(s, state):
    """Redact one string while carrying split private-key state across a field."""
    output = []
    remaining = s
    while True:
        if state["private_key_open"]:
            end = _PRIVATE_KEY_END.search(remaining)
            output.append(_PRIVATE_KEY_MARKER)
            if end is None:
                return "".join(output)
            remaining = remaining[end.end():]
            state["private_key_open"] = False
            continue

        begin = _PRIVATE_KEY_BEGIN.search(remaining)
        end = _PRIVATE_KEY_END.search(remaining)
        if end is not None and (begin is None or end.start() < begin.start()):
            output.append(_PRIVATE_KEY_MARKER)
            remaining = remaining[end.end():]
            continue

        if begin is None:
            output.append(redact_text(remaining))
            return "".join(output)

        end = _PRIVATE_KEY_END.search(remaining, begin.end())
        output.append(redact_text(remaining[:begin.start()]))
        output.append(_PRIVATE_KEY_MARKER)
        if end is None:
            state["private_key_open"] = True
            return "".join(output)
        remaining = remaining[end.end():]


def _walk_and_redact(value, state, nested_json_depth=0):
    if isinstance(value, dict):
        return {
            key: _walk_and_redact(item, state, nested_json_depth)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [
            _walk_and_redact(item, state, nested_json_depth)
            for item in value
        ]
    if not isinstance(value, str):
        return value

    stripped = value.strip()
    if nested_json_depth < _MAX_NESTED_JSON_DEPTH and stripped.startswith(("{", "[")):
        try:
            nested = json.loads(stripped)
        except ValueError:
            pass
        else:
            if isinstance(nested, (dict, list)):
                redacted = _walk_and_redact(nested, state, nested_json_depth + 1)
                # Nothing masked in the decoded form: keep the original text, but still scan it as
                # text, because json.loads drops all but the last of duplicate member names and a
                # secret in a dropped member is invisible to the walk.
                if redacted == nested:
                    return _redact_field_text(value, state)
                # Final text scan, so the walk can only add to what the plain scan masks
                # (it does not visit member names).
                return redact_text(json.dumps(redacted, ensure_ascii=False))
    return _redact_field_text(value, state)


def _redact_structured_field(value):
    state = {"private_key_open": False}
    try:
        decoded = json.loads(value)
    except ValueError:
        return _redact_field_text(value, state)
    redacted = _walk_and_redact(decoded, state)
    # Nothing masked in the decoded form: keep the original text, but still scan it as text
    # (duplicate JSON member names hide all but the last value from the walk).
    if redacted == decoded:
        return _redact_field_text(value, {"private_key_open": False})
    # Final text scan, so the walk can only add to what the plain scan masks (member names,
    # and anything json.loads dropped, are not visited by the walk).
    return redact_text(json.dumps(redacted, ensure_ascii=False))


def redact_row(row):
    for f in _FIELDS:
        if isinstance(row.get(f), str):
            if f in _STRUCTURED_FIELDS:
                row[f] = _redact_structured_field(row[f])
            else:
                row[f] = redact_text(row[f])
    return row


def redact_line(line):
    """Redact one NDJSON line. A blank or non-JSON line passes through unchanged."""
    stripped = line.strip()
    if not stripped:
        return line
    try:
        row = json.loads(stripped)
    except ValueError:
        return line
    if not isinstance(row, dict):
        return line
    return json.dumps(redact_row(row), ensure_ascii=False)


def main():
    # Force UTF-8 on the streams: on Windows (Python < 3.15) stdin/stdout default to the ANSI code
    # page, so a transcript byte like 0x90 would raise UnicodeDecodeError, redact would exit non-zero,
    # and the sync would abort that session forever. surrogateescape keeps any stray bytes round-trippable.
    for stream in (sys.stdin, sys.stdout):
        try:
            stream.reconfigure(encoding="utf-8", errors="surrogateescape")
        except (AttributeError, ValueError):
            pass  # very old python without reconfigure; best-effort
    for line in sys.stdin:
        sys.stdout.write(redact_line(line.rstrip("\n")) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
