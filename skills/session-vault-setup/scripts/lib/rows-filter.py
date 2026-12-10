#!/usr/bin/env python3
"""Filter, redact, bound, and optionally group vault NDJSON rows."""

import argparse
import copy
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parent))
import redact  # noqa: E402


TOOL_RESULTS_MAX_BYTES = 65_536


def _encode_blocks(blocks):
    return json.dumps(blocks, ensure_ascii=True)


def _replace_images(blocks):
    output = copy.deepcopy(blocks)
    for block in output:
        if not isinstance(block, dict):
            continue
        content = block.get("content")
        if isinstance(content, list):
            replaced = []
            for item in content:
                if isinstance(item, dict) and item.get("type") == "image":
                    source = item.get("source") if isinstance(item.get("source"), dict) else {}
                    data = source.get("data", item.get("data", ""))
                    media_type = source.get("media_type", item.get("media_type"))
                    replaced.append(
                        {
                            "type": "image",
                            "omitted": True,
                            "media_type": media_type,
                            "chars": len(data) if isinstance(data, str) else 0,
                        }
                    )
                else:
                    replaced.append(item)
            block["content"] = replaced
    return output


def _text_values(blocks):
    values = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        content = block.get("content")
        if isinstance(content, str):
            values.append(content)
        elif isinstance(content, list):
            for item in content:
                if (
                    isinstance(item, dict)
                    and item.get("type") == "text"
                    and isinstance(item.get("text"), str)
                ):
                    values.append(item["text"])
    return values


def _budgeted_text(text, remaining):
    if remaining >= len(text):
        return text, remaining - len(text)
    truncated = text[:remaining] + f"...[truncated {len(text) - remaining} chars]"
    if len(json.dumps(text, ensure_ascii=True)) <= len(
        json.dumps(truncated, ensure_ascii=True)
    ):
        return text, remaining
    return truncated, 0


def _apply_text_budget(blocks, keep_total):
    output = copy.deepcopy(blocks)
    remaining = keep_total
    for block in output:
        if not isinstance(block, dict):
            continue
        content = block.get("content")
        if isinstance(content, str):
            block["content"], remaining = _budgeted_text(content, remaining)
        elif isinstance(content, list):
            for item in content:
                if (
                    isinstance(item, dict)
                    and item.get("type") == "text"
                    and isinstance(item.get("text"), str)
                ):
                    item["text"], remaining = _budgeted_text(item["text"], remaining)
    return output


def _with_marker(blocks, total_count):
    output = list(blocks)
    omitted = total_count - len(blocks)
    if omitted:
        output.append({"type": "truncated", "omitted_blocks": omitted})
    return output


def _bound_blocks(blocks):
    if len(_encode_blocks(blocks).encode("ascii")) <= TOOL_RESULTS_MAX_BYTES:
        return blocks

    selected = None
    total_count = len(blocks)
    for count in range(total_count, -1, -1):
        prefix = blocks[:count]
        minimal = _with_marker(_apply_text_budget(prefix, 0), total_count)
        if len(_encode_blocks(minimal).encode("ascii")) <= TOOL_RESULTS_MAX_BYTES:
            selected = prefix
            break
    if selected is None:
        raise ValueError("truncation marker exceeds tool_results byte limit")

    total_chars = sum(len(value) for value in _text_values(selected))
    low, high = 0, total_chars
    best = _with_marker(_apply_text_budget(selected, 0), total_count)
    while low <= high:
        keep = (low + high) // 2
        candidate = _with_marker(_apply_text_budget(selected, keep), total_count)
        if len(_encode_blocks(candidate).encode("ascii")) <= TOOL_RESULTS_MAX_BYTES:
            best = candidate
            low = keep + 1
        else:
            high = keep - 1
    return best


def _cap_text(value):
    if not isinstance(value, str):
        value = json.dumps(value, ensure_ascii=False)
    if len(value.encode("utf-8", errors="surrogatepass")) <= TOOL_RESULTS_MAX_BYTES:
        return value
    low, high = 0, len(value)
    while low < high:
        keep = (low + high + 1) // 2
        if (
            len(value[:keep].encode("utf-8", errors="surrogatepass"))
            <= TOOL_RESULTS_MAX_BYTES
        ):
            low = keep
        else:
            high = keep - 1
    return value[:low]


def _process_row(row, redact_secrets):
    output = copy.deepcopy(row)
    if redact_secrets:
        output = redact.redact_row(output)
    if output.get("event_type") == "tool_result":
        already_redacted = output.get("tool_results", "")
        try:
            blocks = json.loads(already_redacted)
            if not isinstance(blocks, list):
                raise TypeError("tool_results must decode to a list")
            blocks = _replace_images(blocks)
            output["tool_results"] = _encode_blocks(_bound_blocks(blocks))
        except Exception:
            output["tool_results"] = _cap_text(already_redacted)
    output.pop("_ln", None)
    return output


def _read_rows(group_mode, redact_secrets):
    rows = []
    previous_ln = 0
    for line in sys.stdin:
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            if group_mode:
                raise
            text = line.rstrip("\n")
            if redact_secrets:
                text = redact.redact_text(text)
            rows.append((None, text))
            continue
        if not isinstance(row, dict):
            if group_mode:
                raise TypeError("each input line must be a JSON object")
            text = line.rstrip("\n")
            if redact_secrets:
                text = redact.redact_text(text)
            rows.append((None, text))
            continue
        line_number = row.get("_ln")
        if group_mode:
            if (
                isinstance(line_number, bool)
                or not isinstance(line_number, int)
                or line_number <= previous_ln
            ):
                raise ValueError(
                    "group mode requires strictly increasing positive integer _ln values"
                )
            previous_ln = line_number
        output = _process_row(row, redact_secrets)
        encoded = json.dumps(output, ensure_ascii=True, separators=(",", ":"))
        rows.append((line_number, encoded))
    return rows


def _make_groups(rows, max_bytes, max_rows):
    if max_bytes <= 0 or max_rows <= 0:
        raise ValueError("group limits must be positive")
    groups = []
    current = []
    current_bytes = 0
    for row in rows:
        row_bytes = len(row[1].encode("ascii")) + 1
        if current and (
            len(current) >= max_rows or current_bytes + row_bytes > max_bytes
        ):
            groups.append(current)
            current = []
            current_bytes = 0
        current.append(row)
        current_bytes += row_bytes
        if row_bytes > max_bytes:
            groups.append(current)
            current = []
            current_bytes = 0
    if current:
        groups.append(current)
    return groups


def _write_groups(directory, groups):
    directory.parent.mkdir(parents=True, exist_ok=True)
    if directory.exists():
        raise FileExistsError(f"group directory already exists: {directory}")
    staging = Path(
        tempfile.mkdtemp(prefix=f".{directory.name}.tmp.", dir=directory.parent)
    )
    try:
        manifest = []
        for index, group in enumerate(groups):
            path = staging / f"g{index:04d}.ndjson"
            with open(path, "w", encoding="ascii", newline="\n") as group_file:
                group_file.write("".join(encoded + "\n" for _, encoded in group))
            cover_to = (
                str(groups[index + 1][0][0] - 1)
                if index + 1 < len(groups)
                else "END"
            )
            manifest.append(
                f"{index}\t{len(group)}\t{group[0][0]}\t{group[-1][0]}\t{cover_to}\n"
            )
        with open(
            staging / "groups.tsv", "w", encoding="ascii", newline="\n"
        ) as manifest_file:
            manifest_file.write("".join(manifest))
        staging.rename(directory)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def _parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--group-dir", type=Path)
    parser.add_argument("--max-bytes", type=int, default=4_000_000)
    parser.add_argument("--max-rows", type=int, default=500)
    return parser.parse_args()


def main():
    args = _parse_args()
    try:
        for stream in (sys.stdin, sys.stdout):
            try:
                stream.reconfigure(encoding="utf-8", errors="surrogateescape")
            except (AttributeError, ValueError):
                pass
        redact_secrets = os.environ.get("VAULT_REDACT_SECRETS") != "0"
        rows = _read_rows(args.group_dir is not None, redact_secrets)
        if args.group_dir is None:
            sys.stdout.write("".join(encoded + "\n" for _, encoded in rows))
        else:
            groups = _make_groups(rows, args.max_bytes, args.max_rows)
            _write_groups(args.group_dir, groups)
    except Exception as exc:
        print(f"rows-filter: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
