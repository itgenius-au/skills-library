#!/usr/bin/env python3
"""sync-antigravity-transcripts-to-bq.py - Sync local Antigravity transcripts to BigQuery.

Companion to the Claude Code and Codex transcript loggers. Antigravity stores
conversation transcripts under:

  ~/.gemini/antigravity/brain/<conversation_id>/.system_generated/logs/transcript.jsonl

and workspace/subagent metadata in:

  ~/.gemini/antigravity/conversation_summaries.db

This script converts Antigravity's JSONL step records into rows for the configured
vault messages table (client=antigravity) so Antigravity conversations are searchable
through the vault.

All targets (BigQuery project, dataset, messages table, gcloud config dir,
machine name, privacy filters) are resolved from ~/.claude/session-vault-setup.config.json via
_vault.py - nothing is hardcoded. No-op unless the vault is enabled and a project
is set.

Usage:
  ./scripts/sync-antigravity-transcripts-to-bq.py [--dry-run]

  --dry-run (or VAULT_DRY_RUN=1) prints the resolved target and what it would
  load, and makes NO BigQuery writes.

Safe to re-run. Deduplication is exact at the row level
(uuid = "antigravity:<session_id>:<step_index>"): each run reads the SET of uuids
already in the vault per session and uploads only the rows not in it.
There is no "max step" checkpoint, so a run that fails part-way through (one batch
loaded, the next not) or a step that shows up late can never leave a permanent gap:
the next run sends exactly the steps still missing. A load that BigQuery rejects, even
for one bad record, fails loudly (--max_bad_records=0 is passed explicitly, so a user's
.bigqueryrc cannot loosen it): the batch file is kept, the bq error is printed, and
the run exits 1. A step_index that repeats inside one transcript: an identical repeat
is collapsed; a conflicting one is kept under its own uuid
("antigravity:<session_id>:<step_index>:<content hash>") so no content is lost.

If the existing-sessions read fails (bq error), this script loads NOTHING: without
that read it cannot tell new steps from loaded ones, and loading would duplicate
rows. It prints a warning and exits 1; the wrapper (sync-transcripts-to-bq.sh)
treats that as a failed Antigravity section only, and the earlier Claude, subagent
and Codex syncs are unaffected.

Opt out with logging.antigravity = false in ~/.claude/session-vault-setup.config.json (default true).
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, SCRIPT_DIR)
sys.path.insert(0, os.path.join(SCRIPT_DIR, "lib"))
import _vault  # noqa: E402
import redact  # noqa: E402

CFG = _vault.resolve()
if not CFG["enabled"] or not CFG["bq_project"]:
    sys.exit(0)
if not CFG.get("antigravity", True):
    # Opted out with logging.antigravity = false.
    sys.exit(0)
os.environ["CLOUDSDK_CONFIG"] = _vault.native_path(CFG["gcloud_config_dir"])
if CFG.get("cloudsdk_python"):
    os.environ["CLOUDSDK_PYTHON"] = CFG["cloudsdk_python"]
_vault.add_cloudsdk_bin_to_path(CFG)

BQ_PROJECT = CFG["bq_project"]
MESSAGES_TABLE = CFG["messages_table"]

UUID_RE = re.compile(
    r"^([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}|[0-9a-f]{32})$",
    re.IGNORECASE,
)
USER_REQUEST_RE = re.compile(
    r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>",
    re.DOTALL,
)
MODEL_CHANGE_RE = re.compile(
    r"Model Selection`\s+from\s+.*?\s+to\s+([^.\n]+)",
    re.IGNORECASE,
)
METADATA_TAG_RE = re.compile(
    r"<(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>.*?</(?:ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>",
    re.DOTALL,
)

END_MARK = "__antigravity_end__"

# Keep each bq load file well below BigQuery CLI's 100 MB uncompressed upload cap.
MAX_BATCH_BYTES = 40 * 1024 * 1024


def antigravity_root() -> Path:
    override = os.environ.get("ANTIGRAVITY_HOME", "").strip()
    if override:
        return Path(os.path.expanduser(override))
    return Path.home() / ".gemini/antigravity"


def machine_name() -> str:
    try:
        return subprocess.check_output(
            ["/usr/sbin/scutil", "--get", "LocalHostName"], text=True
        ).strip()
    except Exception:
        return socket.gethostname().split(".")[0]


MACHINE = CFG["machine_name"] or machine_name()


def normalize_model_slug(raw_model: str | None) -> str | None:
    """Normalize display model names (e.g. 'Gemini 4 Argon (Medium)') into a clean
    slug matching claude_vault_stats_view.sql's ^[A-Za-z0-9<][A-Za-z0-9._<>-]{0,63}$."""
    if not raw_model or not isinstance(raw_model, str):
        return None
    cleaned = raw_model.strip().lower()
    if not cleaned or cleaned == "none":
        return None
    slug = re.sub(r"[^a-z0-9._-]+", "-", cleaned).strip("-._")
    if not slug or not re.match(r"^[a-z0-9]", slug):
        return None
    return slug[:64]


def extract_user_request(raw_content: str | None) -> str:
    """Extract the user's prompt text from Antigravity's <USER_REQUEST> wrapper."""
    if not raw_content or not isinstance(raw_content, str):
        return ""
    match = USER_REQUEST_RE.search(raw_content)
    if match:
        return match.group(1).strip()
    stripped = METADATA_TAG_RE.sub("", raw_content).strip()
    return stripped


def compact_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def uri_to_path(uri: str) -> str | None:
    if not uri or not isinstance(uri, str):
        return None
    if uri.startswith("file://"):
        parsed = urlparse(uri)
        if parsed.path:
            return unquote(parsed.path).rstrip("/") or "/"
    elif uri.startswith("/"):
        return uri.rstrip("/") or "/"
    return None


def load_conversation_metadata(root: Path | None = None) -> dict[str, dict[str, Any]]:
    """Read workspace_uris and parent_conversation_id from conversation_summaries.db."""
    base = root if root is not None else antigravity_root()
    db_path = base / "conversation_summaries.db"
    meta: dict[str, dict[str, Any]] = {}
    if not db_path.exists():
        return meta
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
        try:
            cur = conn.execute(
                "SELECT conversation_id, workspace_uris, parent_conversation_id, agent_name "
                "FROM conversation_summaries"
            )
            for cid, raw_uris, parent_id, agent_name in cur:
                if not cid:
                    continue
                project_dir = None
                if raw_uris:
                    try:
                        uris = json.loads(raw_uris)
                        if isinstance(uris, list):
                            for u in uris:
                                p = uri_to_path(u)
                                if p:
                                    project_dir = p
                                    break
                    except Exception:
                        pass
                meta[str(cid)] = {
                    "project_dir": project_dir,
                    "is_sidechain": bool(parent_id and str(parent_id).strip()),
                    "agent_name": str(agent_name).strip() if agent_name else None,
                }
        finally:
            conn.close()
    except Exception:
        pass
    return meta


def fetch_existing_uuids() -> dict[str, set[str]] | None:
    """Return {session_id: {uuid, ...}} for Antigravity rows already in BigQuery.

    Returns None when the read fails: the caller must then load nothing (no dedup
    baseline means every step would be loaded again)."""
    print("=== Fetching existing Antigravity vault sessions ===")
    query = (
        "SELECT session_id, uuids FROM ("
        "SELECT session_id, STRING_AGG(DISTINCT uuid, ',') AS uuids "
        f"FROM `{BQ_PROJECT}.{MESSAGES_TABLE}` "
        "WHERE client = 'antigravity' AND STARTS_WITH(uuid, 'antigravity:') "
        "GROUP BY session_id "
        # A sentinel row, so "the query ran and returned its result" is distinguishable from
        # empty output (a vault with no Antigravity rows yet, or a bq that did not wait).
        f"UNION ALL SELECT '{END_MARK}' AS session_id, '' AS uuids)"
    )
    try:
        res = subprocess.run(
            [
                _vault.bq_exe(),
                "query",
                "--nouse_legacy_sql",
                "--synchronous_mode=true",
                "--format=csv",
                "--max_rows=1000000",
                "--project_id=" + BQ_PROJECT,
                query,
            ],
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        print(f"  WARNING: could not run bq: {exc}", file=sys.stderr)
        return None
    if res.returncode != 0:
        print(f"  WARNING: bq query failed: {res.stderr}", file=sys.stderr)
        return None

    existing: dict[str, set[str]] = {}
    # One session's uuid list can pass csv's default 128 KB field cap (a long session).
    csv.field_size_limit(2**31 - 1)
    records = list(csv.reader(res.stdout.splitlines()))
    complete = False
    if not records or [c.strip() for c in records[0]] != ["session_id", "uuids"]:
        print(f"  WARNING: unexpected bq query output: {res.stdout[:200]!r}", file=sys.stderr)
        return None
    for parts in records[1:]:
        if len(parts) != 2 or not parts[0].strip():
            print(f"  WARNING: malformed bq query row: {parts!r}", file=sys.stderr)
            return None
        if parts[0].strip() == END_MARK:
            complete = True
            continue
        existing[parts[0].strip()] = {p.strip() for p in parts[1].split(",") if p.strip()}
    if not complete:
        print("  WARNING: bq query result is incomplete (no end marker)", file=sys.stderr)
        return None
    print(f"  Vault already has {len(existing):,} Antigravity sessions")
    return existing


def session_id_from_path(path: Path) -> str | None:
    """Extract <conversation_id> from .../brain/<conversation_id>/.system_generated/logs/transcript.jsonl."""
    try:
        candidate = path.parent.parent.parent.name
    except Exception:
        return None
    match = UUID_RE.match(candidate)
    return match.group(1).lower() if match else None


def iter_antigravity_files(root: Path | None = None) -> list[Path]:
    base = (root if root is not None else antigravity_root()) / "brain"
    if not base.is_dir():
        return []
    files: list[Path] = []
    for child in sorted(base.iterdir()):
        if not child.is_dir() or child.is_symlink():
            continue
        transcript = child / ".system_generated" / "logs" / "transcript.jsonl"
        if transcript.is_file() and not transcript.is_symlink():
            files.append(transcript)
    return files


def infer_project_dir_from_tool_calls(tool_calls: Any) -> str | None:
    """Fallback workspace inference when conversation_summaries.db has no workspace_uris."""
    if not isinstance(tool_calls, list):
        return None
    for tc in tool_calls:
        if not isinstance(tc, dict):
            continue
        args = tc.get("args")
        if not isinstance(args, dict):
            continue
        for key in ("Path", "TargetFile", "DirectoryPath", "SearchPath", "Cwd"):
            val = args.get(key)
            if isinstance(val, str) and val.startswith("/"):
                m = re.match(
                    r"^(/Users/[^/]+/\.gemini/antigravity/scratch/[^/]+|"
                    r"/(?:Users|home)/[^/]+/[^/.][^/]*/[^/]+)",
                    val,
                    re.IGNORECASE,
                )
                if m:
                    return m.group(1)
    return None


def parse_antigravity_file(
    path: Path,
    conv_meta: dict[str, Any] | None = None,
    existing_uuids: set[str] | frozenset[str] | None = None,
) -> tuple[str | None, str | None, list[dict[str, Any]], int]:
    """Parse one Antigravity transcript.jsonl into vault message rows.

    Returns (session_id, project_dir, new_rows, total_valid_steps).
    Only rows whose uuid is not in existing_uuids are returned in new_rows.
    """
    session_id = session_id_from_path(path)
    if not session_id:
        return None, None, [], 0

    meta = conv_meta or {}
    project_dir: str | None = meta.get("project_dir")
    is_sidechain: bool = bool(meta.get("is_sidechain", False))
    entrypoint = "antigravity/subagent" if is_sidechain else "antigravity"
    model: str | None = None

    raw_events: list[tuple[int, dict[str, Any]]] = []
    try:
        with path.open(encoding="utf-8", errors="replace") as fh:
            for line_no, line in enumerate(fh):
                line = line.strip()
                if not line:
                    continue
                try:
                    evt = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(evt, dict):
                    continue
                raw_idx = evt.get("step_index")
                step_idx = raw_idx if isinstance(raw_idx, int) else line_no
                if not project_dir and evt.get("tool_calls"):
                    project_dir = infer_project_dir_from_tool_calls(evt.get("tool_calls"))
                raw_events.append((step_idx, evt))
    except OSError:
        return session_id, project_dir, [], 0

    rows: list[dict[str, Any]] = []
    total_valid_steps = 0

    # Step order. The uuid is session + step, so a repeated step_index must not collide:
    # an identical repeat is collapsed, a conflicting one gets ":<n>" on its uuid (an
    # unusable event never uses up its step).
    raw_events.sort(key=lambda pair: pair[0])
    step_signatures: dict[int, list[str]] = {}
    conflicting_repeats = 0
    already = existing_uuids or ()
    for step_idx, evt in raw_events:
        raw_content = evt.get("content")
        if isinstance(raw_content, str) and "<USER_SETTINGS_CHANGE>" in raw_content:
            m = MODEL_CHANGE_RE.search(raw_content)
            if m:
                slug = normalize_model_slug(m.group(1))
                if slug:
                    model = slug

        ts = evt.get("created_at")
        if not ts or not isinstance(ts, str):
            continue

        evt_type = evt.get("type") or ""
        source = evt.get("source") or ""
        row_id = f"antigravity:{session_id}:{step_idx}"

        base: dict[str, Any] = {
            "session_id": session_id,
            "timestamp": ts,
            "project_dir": project_dir or None,
            "machine": MACHINE,
            "client": "antigravity",
            "entrypoint": entrypoint,
            "model": model,
            "uuid": row_id,
            "event_type": evt_type or source or None,
            "is_sidechain": True if is_sidechain else None,
        }

        row: dict[str, Any] | None = None

        if evt_type == "USER_INPUT" or source == "USER_EXPLICIT":
            text = extract_user_request(raw_content if isinstance(raw_content, str) else "")
            if text:
                row = {
                    **base,
                    "role": "user",
                    "content": text,
                }

        elif evt_type == "PLANNER_RESPONSE":
            content_text = None
            if isinstance(raw_content, str) and raw_content.strip():
                content_text = raw_content
            elif isinstance(evt.get("thinking"), str) and evt["thinking"].strip():
                content_text = evt["thinking"]

            tool_calls = evt.get("tool_calls")
            tc_json = (
                compact_json(tool_calls)
                if isinstance(tool_calls, list) and len(tool_calls) > 0
                else None
            )
            in_tok = evt.get("input_tokens")
            out_tok = evt.get("output_tokens")
            cache_tok = evt.get("cache_read_tokens")

            if (
                content_text is not None
                or tc_json is not None
                or in_tok is not None
                or out_tok is not None
            ):
                row = {
                    **base,
                    "role": "assistant",
                    "content": content_text,
                    "tool_calls": tc_json,
                    "input_tokens": in_tok if isinstance(in_tok, int) else None,
                    "output_tokens": out_tok if isinstance(out_tok, int) else None,
                    "cache_read_input_tokens": cache_tok if isinstance(cache_tok, int) else None,
                }

        elif evt_type == "GENERIC" and source == "MODEL":
            res_text = None
            if isinstance(raw_content, str) and raw_content.strip():
                res_text = raw_content
            elif isinstance(evt.get("error"), str) and evt["error"].strip():
                res_text = evt["error"]
            if res_text is not None:
                row = {
                    **base,
                    "role": "tool",
                    "content": None,
                    "tool_results": res_text,
                }

        elif evt_type == "CHECKPOINT":
            in_tok = evt.get("input_tokens")
            out_tok = evt.get("output_tokens")
            cache_tok = evt.get("cache_read_tokens")
            if isinstance(in_tok, int) or isinstance(out_tok, int):
                row = {
                    **base,
                    "role": "system",
                    "content": None,
                    "input_tokens": in_tok if isinstance(in_tok, int) else None,
                    "output_tokens": out_tok if isinstance(out_tok, int) else None,
                    "cache_read_input_tokens": cache_tok if isinstance(cache_tok, int) else None,
                }

        elif evt_type == "ERROR_MESSAGE":
            err_text = None
            if isinstance(raw_content, str) and raw_content.strip():
                err_text = raw_content
            elif isinstance(evt.get("error"), str) and evt["error"].strip():
                err_text = evt["error"]
            if err_text is not None:
                row = {
                    **base,
                    "role": "system",
                    "level": "error",
                    "content": err_text,
                }

        if row is not None:
            signature = json.dumps(
                {k: v for k, v in row.items() if k != "uuid"}, sort_keys=True, default=str
            )
            seen = step_signatures.setdefault(step_idx, [])
            if signature in seen:
                continue  # an identical repeat of an event already kept
            if seen:
                conflicting_repeats += 1
                digest = hashlib.sha1(signature.encode("utf-8", "replace")).hexdigest()[:8]
                row["uuid"] = f"{row_id}:{digest}"
            seen.append(signature)
            total_valid_steps += 1
            if row["uuid"] not in already:
                clean_row = {k: v for k, v in row.items() if v is not None}
                if CFG.get("redact_secrets", True):
                    clean_row = redact.redact_row(clean_row)
                rows.append(clean_row)

    if conflicting_repeats:
        print(
            f"  WARNING: {path}: {conflicting_repeats} event(s) reuse a step_index with "
            "different content; kept under their own uuid",
            file=sys.stderr,
        )
    return session_id, project_dir, rows, total_valid_steps


def write_ndjson_batches(
    rows: list[dict[str, Any]], max_bytes: int = MAX_BATCH_BYTES
) -> list[str]:
    """Write rows into one or more NDJSON files capped at max_bytes each."""
    paths: list[str] = []
    current_tmp = None
    current_bytes = 0

    try:
        for row in rows:
            line = json.dumps(row, ensure_ascii=False) + "\n"
            encoded_len = len(line.encode("utf-8", errors="replace"))
            if current_tmp is not None and current_bytes + encoded_len > max_bytes and current_bytes > 0:
                current_tmp.close()
                current_tmp = None
                current_bytes = 0
            if current_tmp is None:
                current_tmp = tempfile.NamedTemporaryFile(
                    "w", encoding="utf-8", suffix=".ndjson", delete=False
                )
                paths.append(current_tmp.name)
            current_tmp.write(line)
            current_bytes += encoded_len
    finally:
        if current_tmp is not None:
            current_tmp.close()

    return paths


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    dry_run = args.dry_run or os.environ.get("VAULT_DRY_RUN") == "1"

    target = f"{BQ_PROJECT}:{MESSAGES_TABLE}"
    print("=== session-vault Antigravity syncer ===")
    print(f"  Target: {target}")
    if dry_run:
        print("  Mode: DRY RUN (no BigQuery writes)")
    print()

    existing_uuids_map = fetch_existing_uuids()
    if existing_uuids_map is None:
        print(
            "WARNING: could not read existing Antigravity vault rows from BigQuery. "
            "Skipping the Antigravity sync this run (nothing loaded, so nothing is "
            "duplicated); the next run retries.",
            file=sys.stderr,
        )
        return 1
    root = antigravity_root()
    conv_meta_map = load_conversation_metadata(root)
    files = iter_antigravity_files(root)

    print()
    print("=== Scanning Antigravity transcripts ===")
    print(f"  Found {len(files):,} Antigravity JSONL files")

    exclude_globs = CFG.get("exclude_project_globs") or []
    seen_local: set[str] = set()
    new_rows: list[dict[str, Any]] = []
    files_processed = 0
    skipped_existing = 0
    skipped_duplicate = 0
    skipped_excluded = 0
    skipped_no_session = 0
    skipped_no_rows = 0

    for path in files:
        sid_hint = session_id_from_path(path)
        if not sid_hint:
            skipped_no_session += 1
            continue
        if sid_hint in seen_local:
            skipped_duplicate += 1
            continue

        meta = conv_meta_map.get(sid_hint, {})
        have_uuids = existing_uuids_map.get(sid_hint, set())

        sid, project_dir, rows, total_valid = parse_antigravity_file(
            path, conv_meta=meta, existing_uuids=have_uuids
        )
        if not sid:
            skipped_no_session += 1
            continue

        seen_local.add(sid)

        if exclude_globs and project_dir and _vault.is_excluded(project_dir, exclude_globs):
            skipped_excluded += 1
            continue

        if total_valid == 0:
            skipped_no_rows += 1
            continue

        if not rows:
            skipped_existing += 1
            continue

        files_processed += 1
        new_rows.extend(rows)

    print(f"  Files processed: {files_processed:,}")
    print(f"  Files skipped (already in vault): {skipped_existing:,}")
    print(f"  Files skipped (excluded project): {skipped_excluded:,}")
    print(f"  Files skipped (duplicate local copy): {skipped_duplicate:,}")
    print(f"  Files skipped (no session id): {skipped_no_session:,}")
    print(f"  Files skipped (no uploadable rows): {skipped_no_rows:,}")
    print(f"  New rows: {len(new_rows):,}")

    if not new_rows:
        print()
        print("All Antigravity sessions already in BQ. Nothing to sync.")
        return 0

    batches = write_ndjson_batches(new_rows)
    total_mb = sum(os.path.getsize(p) for p in batches) / 1_048_576

    print()
    print(
        f"=== Uploading {len(new_rows):,} rows ({total_mb:.1f} MB across {len(batches)} batch(es)) ==="
    )
    print(f"  Into: {target}")
    if dry_run:
        print(f"DRY RUN - skipping upload. NDJSON batch(es): {', '.join(batches)}")
        return 0

    for idx, ndjson in enumerate(batches, 1):
        res = subprocess.run(
            [
                _vault.bq_exe(),
                "load",
                "--source_format=NEWLINE_DELIMITED_JSON",
                "--project_id=" + BQ_PROJECT,
                "--max_bad_records=0",
                MESSAGES_TABLE,
                ndjson,
            ],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            print(
                f"bq load failed on batch {idx}/{len(batches)}:\n{res.stderr}",
                file=sys.stderr,
            )
            print(f"NDJSON preserved at: {ndjson}", file=sys.stderr)
            for leftover in batches[idx:]:
                try:
                    os.unlink(leftover)
                except OSError:
                    pass
            print(
                "Earlier batches are already loaded; the next run loads the rest "
                "(dedup reads the loaded uuids per session).",
                file=sys.stderr,
            )
            return 1
        os.unlink(ndjson)

    print(f"Done. Uploaded {len(new_rows):,} Antigravity rows.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
