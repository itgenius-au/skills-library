#!/usr/bin/env python3
"""Fix an exact substring in a task's description (html_notes), then read it back.

Use it ONLY to fix an exact substring (a typo, a garbled character, a wrong link) in
an existing description. Descriptions stay append-only for new content: add a new
section with append_description.py. Asana keeps no description history, so this
script is built to fail closed.

    replace_in_description.py <task> --old "<exact text>" --new "<text>" [--old ... --new ...]
    replace_in_description.py <task> --pairs-file pairs.json     # [{"old": "...", "new": "..."}]
    replace_in_description.py <task> --old ... --new ... --count 2
    replace_in_description.py <task> --old ... --new ... --dry-run

Pairs apply in the order given, each to the text the earlier pairs left. The match is
exact, on the stored html_notes (so a link holds `&amp;` where the page shows `&`).
Each `old` must occur exactly once, or exactly --count N times when you pass it. Any
other count refuses (exit 2) and nothing is written. An empty `old` refuses. The
result must pass the same tag check as wrap_body() (no <p>, <br>, <div>, <img>, <th>)
and its tags must be balanced, or the script refuses.

--dry-run reads the task and prints each pair with about 60 characters of context and
the match count. It writes nothing.

A write PUTs html_notes, reads the task again, and checks that every `old` is gone (or
reduced by the replaced count) and every `new` is present. A miss prints FAILED and
exits 1. It prints the task link.

It does NOT add an author line: it edits existing text and adds no new block.
Pairs files are read as UTF-8.
"""

import argparse
import html
import json
import re
import subprocess
import sys
from html.parser import HTMLParser

import _asana
from _asana import (
    add_token_args, extract_task_gid, fetch_token, read_text_file, request, task_url,
    token_request, unsupported_tags,
)

CONTEXT = 60
VOID_TAGS = frozenset({"hr", "br", "img"})


class _Balance(HTMLParser):
    """Collects tag-nesting problems. <hr> has no closing tag in Asana rich text."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.stack, self.problems = [], []

    def handle_starttag(self, tag, attrs):
        if tag not in VOID_TAGS:
            self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        pass

    def handle_endtag(self, tag):
        if tag in VOID_TAGS:
            return
        if not self.stack or self.stack[-1] != tag:
            self.problems.append(f"</{tag}> does not match an open tag")
        else:
            self.stack.pop()


def balance_problems(html_text: str) -> list:
    parser = _Balance()
    parser.feed(html_text or "")
    parser.close()
    problems = list(parser.problems)
    problems += [f"<{t}> is never closed" for t in parser.stack]
    return problems


def load_pairs(args, parser) -> list:
    """Return [(old, new)] from --old/--new or --pairs-file, or exit 2 with the reason."""
    if args.pairs_file:
        if args.old or args.new:
            parser.error("use --pairs-file or --old/--new, not both")
        try:
            raw = json.loads(read_text_file(args.pairs_file))
        except (OSError, ValueError) as exc:
            print(f"REFUSING: cannot read --pairs-file {args.pairs_file!r}: {exc}", file=sys.stderr)
            raise SystemExit(2)
        if not isinstance(raw, list) or not raw or not all(
                isinstance(p, dict) and isinstance(p.get("old"), str) and isinstance(p.get("new"), str)
                for p in raw):
            print('REFUSING: --pairs-file must hold a non-empty list of {"old": "...", "new": "..."}',
                  file=sys.stderr)
            raise SystemExit(2)
        pairs = [(p["old"], p["new"]) for p in raw]
    else:
        if not args.old:
            parser.error("give --old/--new or --pairs-file")
        if len(args.old) != len(args.new):
            parser.error("each --old needs a matching --new, in the same order")
        pairs = list(zip(args.old, args.new))
    for index, (old, _new) in enumerate(pairs, 1):
        if old == "":
            print(f"REFUSING: pair {index} has an empty old text; nothing written", file=sys.stderr)
            raise SystemExit(2)
    return pairs


def context_of(text: str, start: int, length: int) -> str:
    before = text[max(0, start - CONTEXT):start]
    after = text[start + length:start + length + CONTEXT]
    return f"...{before}[{text[start:start + length]}]{after}..."


def plan(current: str, pairs: list, count: int):
    """Apply the pairs in order. Return (result, report lines). Exit 2 on a bad match count."""
    text, lines = current, []
    for index, (old, new) in enumerate(pairs, 1):
        found = text.count(old)
        if found != count:
            want = "exactly once" if count == 1 else f"exactly {count} times"
            print(f"REFUSING: pair {index} old text {old!r} occurs {found} time(s); "
                  f"want {want}. Nothing written.", file=sys.stderr)
            raise SystemExit(2)
        lines.append(f"Pair {index}: {found} match(es)")
        position = text.find(old)
        lines.append("  before: " + context_of(text, position, len(old)))
        text = text.replace(old, new)
        lines.append("  after:  " + context_of(text, position, len(new)))
    return text, lines


def check_result(before: str, after: str) -> None:
    bad = unsupported_tags(after)
    if bad:
        print("REFUSING: the result would hold tag(s) Asana rejects: "
              + ", ".join(f"<{t}>" for t in bad) + ". Nothing written.", file=sys.stderr)
        raise SystemExit(2)
    problems = balance_problems(after)
    # A description that was already unbalanced must stay fixable: refuse only a new problem.
    if problems and not balance_problems(before):
        print("REFUSING: the result is not well-formed: " + "; ".join(problems)
              + ". Nothing written.", file=sys.stderr)
        raise SystemExit(2)


def _visible_text(html_text: str) -> str:
    """The description's words with tags dropped, entities decoded and whitespace
    collapsed. Asana may re-serialise markup, but it keeps the words."""
    text = re.sub(r"<[^>]+>", "", html_text)
    return " ".join(html.unescape(text).split())


def verify(readback: str, expected: str, pairs: list) -> list:
    """Return what the read-back got wrong (empty = good)."""
    misses = []
    if readback != expected and _visible_text(readback) != _visible_text(expected):
        # Catches a lost or changed section, not only the replaced words.
        misses.append("the description text differs from what was written")
    # Asana may store a character as an entity (a straight quote as &quot; or &#34;), so
    # count in entity-decoded text, the same on both sides, to avoid false failures.
    got, want = html.unescape(readback), html.unescape(expected)
    for old, new in pairs:
        old_text, new_text = html.unescape(old), html.unescape(new)
        if got.count(old_text) != want.count(old_text):
            misses.append(f"old text {old!r} occurs {got.count(old_text)} time(s), "
                          f"expected {want.count(old_text)}")
        # A later pair may rewrite an earlier pair's new text: only demand what the final text holds.
        if new_text and new_text in want and new_text not in got:
            misses.append(f"new text {new!r} is not present")
    return misses


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("task")
    p.add_argument("--old", action="append", default=[], help="exact text to replace (repeatable)")
    p.add_argument("--new", action="append", default=[], help="replacement text (repeatable)")
    p.add_argument("--pairs-file", help='JSON list of {"old": ..., "new": ...}, read as UTF-8')
    p.add_argument("--count", type=int, default=1,
                   help="how many times each old text must occur (default 1)")
    p.add_argument("--dry-run", action="store_true")
    add_token_args(p)
    _asana.add_approved_arg(p)
    args = p.parse_args()
    token_kwargs = token_request(args)
    if args.count < 1:
        p.error("--count must be 1 or more")
    pairs = load_pairs(args, p)

    task_gid = extract_task_gid(args.task)
    try:
        token = fetch_token(**token_kwargs)
    except subprocess.CalledProcessError as exc:
        sys.exit(f"nothing written: could not read secret "
                 f"{token_kwargs.get('secret_name', 'default')!r}: "
                 f"{(exc.stderr or '').strip() or exc}")

    current = request("GET", f"/tasks/{task_gid}", token,
                      params={"opt_fields": "html_notes"})["data"].get("html_notes") or ""
    result, report = plan(current, pairs, args.count)
    check_result(current, result)
    print("\n".join(report))

    if args.dry_run:
        print("DRY RUN - nothing written")
        return

    _asana.write_gate(args)
    # Asana has no conditional write, so re-read just before the write: if a teammate
    # changed the description since the first read, writing our copy would erase it.
    latest = request("GET", f"/tasks/{task_gid}", token,
                     params={"opt_fields": "html_notes"})["data"].get("html_notes") or ""
    if latest != current:
        print("REFUSING: the description changed while this ran. Nothing written. "
              "Run it again.", file=sys.stderr)
        raise SystemExit(3)
    request("PUT", f"/tasks/{task_gid}", token, data={"data": {"html_notes": result}})
    try:
        readback = request("GET", f"/tasks/{task_gid}", token,
                           params={"opt_fields": "html_notes"})["data"].get("html_notes") or ""
    except Exception as exc:
        print(f"FAILED: written, but could not read {task_url(task_gid)} back: {exc}", file=sys.stderr)
        raise SystemExit(1)
    misses = verify(readback, result, pairs)
    if misses:
        print(f"FAILED: read-back does not match on {task_url(task_gid)}: " + "; ".join(misses),
              file=sys.stderr)
        raise SystemExit(1)
    print(f"Replaced {len(pairs)} pair(s), read back OK: {task_url(task_gid)}")


if __name__ == "__main__":
    main()
