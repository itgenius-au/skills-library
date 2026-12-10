#!/usr/bin/env python3
"""Rename a Claude Code session, and repair renames that the UI misrouted.

Claude Code stores a session title as a `custom-title` record appended to the
session's own transcript. The UI writes that record into the project folder for
the workspace that is open at the time, rather than the folder that actually
holds the transcript. Rename a worktree session from the parent workspace and
the title lands in a one-line file with no messages; the session then shows up
in the history list but fails to open with "No conversation found with session
ID". The transcript is never touched, only stranded.

This tool resolves a session by ID across every project folder, so it writes the
title where the transcript really is.

    claude_session_rename.py <session-id> "New Title"
    claude_session_rename.py --self "New Title"
    claude_session_rename.py --show [<session-id> | --self]
    claude_session_rename.py --list-orphans
    claude_session_rename.py --repair-orphans [--apply]
    claude_session_rename.py --where [search]

Orphan repair moves the stray stubs to projects/_orphaned-title-stubs/ rather
than deleting them.

A session is only listed and resumable from the directory it ran in, so a
worktree session never appears in the parent workspace's history. `--where`
prints the directory to open, and the command to resume it.
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

ARCHIVE_NAME = "_orphaned-title-stubs"


def default_projects() -> Path:
    """`~/.claude/projects`, or `$CLAUDE_CONFIG_DIR/projects` when that is set."""
    base = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(base) if base else Path.home() / ".claude") / "projects"


PROJECTS = default_projects()
ARCHIVE = PROJECTS / ARCHIVE_NAME


def configure(projects: Path) -> None:
    """Point every command at another projects folder (used by --projects-dir and tests)."""
    global PROJECTS, ARCHIVE
    PROJECTS = Path(projects).expanduser()
    ARCHIVE = PROJECTS / ARCHIVE_NAME
MESSAGE_TYPES = ("user", "assistant")


@dataclass
class Transcript:
    path: Path
    messages: int = 0
    titles: list[str] = field(default_factory=list)
    # True when an automatic `ai-title` line comes after the last custom title. After a
    # compaction or resume Claude Code reads the title from the end of the file, so a
    # custom title written long ago no longer shows.
    buried: bool = False

    @property
    def is_stub(self) -> bool:
        """A title-only file: carries a title but not a single message."""
        return self.messages == 0 and bool(self.titles)

    @property
    def title(self) -> str | None:
        return self.titles[-1] if self.titles else None


def scan(path: Path) -> Transcript:
    t = Transcript(path)
    try:
        with path.open(encoding="utf-8", errors="ignore") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue  # torn line from a hard shutdown; ignore
                kind = rec.get("type")
                if kind in MESSAGE_TYPES:
                    t.messages += 1
                elif kind == "custom-title":
                    t.titles.append(rec.get("customTitle"))
                    t.buried = False
                elif kind == "ai-title" and t.titles:
                    t.buried = True
    except OSError as exc:
        print(f"warn: cannot read {path}: {exc}", file=sys.stderr)
    return t


def find(session_id: str) -> list[Transcript]:
    """Every file for this session, across all project folders."""
    found = [
        scan(p)
        for p in PROJECTS.glob(f"*/{session_id}.jsonl")
        if ARCHIVE not in p.parents
    ]
    return sorted(found, key=lambda t: t.messages, reverse=True)


def _append_record(path: Path, record: dict) -> None:
    """Append one custom-title JSON line, healing a missing trailing newline
    first so a torn final line (hard shutdown) can't merge with the new record."""
    line = json.dumps(record, separators=(",", ":")) + "\n"
    try:
        with path.open("rb") as fh:
            fh.seek(-1, os.SEEK_END)
            needs_nl = fh.read(1) != b"\n"
    except OSError:
        needs_nl = False  # empty/unseekable file: nothing to heal
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        if needs_nl:
            fh.write("\n")
        fh.write(line)


def _nonclobber(dest: Path) -> Path:
    """A destination path that does not exist, so archiving a stub never
    overwrites a previously archived one (the deletes-nothing guarantee)."""
    if not dest.exists():
        return dest
    n = 1
    while (cand := dest.with_name(f"{dest.stem}.{n}{dest.suffix}")).exists():
        n += 1
    return cand


def rename(session_id: str, title: str) -> int:
    hits = find(session_id)
    if not hits:
        print(f"error: no transcript found for session {session_id} under {PROJECTS}", file=sys.stderr)
        return 1

    real = next((t for t in hits if t.messages), None)
    if real is None:
        print(
            f"error: session {session_id} has only title stubs and no messages.\n"
            f"       The conversation is not on this machine.",
            file=sys.stderr,
        )
        return 1

    if real.title == title and not real.buried:
        print("unchanged")
        return 0
    if real.title == title:
        _append_record(real.path, {"type": "custom-title", "customTitle": title, "sessionId": session_id})
        print(f're-applied "{title}" (a newer automatic title had hidden it)')
        return 0

    record = {"type": "custom-title", "customTitle": title, "sessionId": session_id}
    _append_record(real.path, record)

    was = real.title
    print(f'renamed {session_id} -> "{title}"' + (f' (was "{was}")' if was else ""))
    print(f"  {real.path}")
    print(f"  {real.messages} messages")
    return 0


SELF_ENV = "CLAUDE_CODE_SESSION_ID"
EXIT_SKIP = 3


def self_id() -> str | None:
    """This session's own id, from the environment, or None when it is not set."""
    return os.environ.get(SELF_ENV, "").strip() or None


def show(session_id: str) -> int:
    """Print the current title: the LAST custom-title line of the real transcript."""
    hits = find(session_id)
    real = next((t for t in hits if t.messages), None)
    if real is None:
        print(f"error: no transcript found for session {session_id} under {PROJECTS}", file=sys.stderr)
        return 1
    print(real.title or "(none)")
    return 0


def heal_file(path: Path) -> int:
    """Re-append the last custom title when a newer automatic title hides it. Quiet otherwise.

    For a SessionStart hook (resume, compact), which passes the transcript path
    from its stdin. A file it cannot write (locked) is reported on stderr and left as it is."""
    if not path.is_file():
        return 0
    t = scan(path)
    if t.messages and t.title and t.buried:
        try:
            _append_record(path, {"type": "custom-title", "customTitle": t.title, "sessionId": path.stem})
        except OSError as exc:
            print(f"warn: cannot write {path}: {exc}", file=sys.stderr)
            return 0
        print(f're-applied "{t.title}"')
    return 0


def orphans() -> list[Transcript]:
    """Title-only stubs that shadow a real transcript living somewhere else."""
    out = []
    for p in PROJECTS.glob("*/*.jsonl"):
        if ARCHIVE in p.parents:
            continue
        t = scan(p)
        if t.is_stub:
            out.append(t)
    return sorted(out, key=lambda t: t.path.name)


def repair(apply: bool) -> int:
    stubs = orphans()
    if not stubs:
        print("no orphaned title stubs found")
        return 0

    print(f"{len(stubs)} orphaned title stub(s)\n")
    repaired = stranded = conflicts = 0

    for stub in stubs:
        sid = stub.path.stem
        real = next((t for t in find(sid) if t.messages), None)
        print(f'{sid}  "{stub.title}"')

        if real is None:
            print("   NO real transcript on this machine -- leaving stub in place\n")
            stranded += 1
            continue

        print(f"   real: {real.path.parent.name} ({real.messages} messages)")
        if real.title and real.title != stub.title:
            # Which title is newer cannot be verified (records carry no time), so
            # never overwrite one the transcript already has. Leave the stub.
            print(f'   CONFLICT: transcript already titled "{real.title}", stub says "{stub.title}"')
            print("   leaving stub in place; pick the title with:")
            print(f'     claude_session_rename.py {sid} "<title>"\n')
            conflicts += 1
            continue

        if not apply:
            print("   would append title to real transcript, archive stub\n")
            repaired += 1
            continue

        record = {"type": "custom-title", "customTitle": stub.title, "sessionId": sid}
        _append_record(real.path, record)

        dest_dir = ARCHIVE / stub.path.parent.name
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = _nonclobber(dest_dir / stub.path.name)
        shutil.move(str(stub.path), str(dest))
        print(f"   title applied; stub archived -> {dest}\n")
        repaired += 1

    verb = "repaired" if apply else "repairable"
    print(f"{repaired} {verb}" + (f", {stranded} stranded (no transcript)" if stranded else "")
          + (f", {conflicts} left for you (title conflict)" if conflicts else ""))
    if not apply:
        print("\ndry run -- re-run with --apply to write")
    return 0


def slug(path: str) -> str:
    """How Claude Code encodes a working directory into a project folder name."""
    return re.sub(r"[/.]", "-", path)


def session_dir(path: Path) -> str | None:
    """The directory a session must be resumed from.

    A session records many cwds: it starts in the main checkout and may then move
    into a worktree, at which point its transcript is re-keyed to the worktree's
    project folder. The directory that matters is the one whose slug equals the
    folder the transcript actually sits in -- so match on that, and only fall back
    to the most-used cwd.
    """
    folder = path.parent.name
    seen = collections.Counter()
    with path.open(encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            cwd = rec.get("cwd")
            if cwd:
                seen[cwd] += 1
                if slug(cwd) == folder:
                    return cwd
    return seen.most_common(1)[0][0] if seen else None


def where(search: str | None) -> int:
    """Show every titled session, and how to get back into it."""
    rows = []
    for p in PROJECTS.glob("*/*.jsonl"):
        if ARCHIVE in p.parents:
            continue
        t = scan(p)
        if not t.titles or not t.messages:
            continue
        if search and search.lower() not in (t.title or "").lower():
            continue
        rows.append((t.title, p.stem, t.messages, session_dir(p)))

    if not rows:
        print("no titled sessions found" + (f" matching {search!r}" if search else ""))
        return 0

    for title, sid, msgs, cwd in sorted(rows, key=lambda r: -r[2]):
        live = cwd and os.path.isdir(cwd)
        print(f'"{title}"  ({msgs} messages)')
        if not cwd:
            print("   no working directory recorded\n")
            continue
        print(f"   open this folder in VS Code / Claude Desktop:")
        print(f"     {cwd}" + ("" if live else "   <-- MISSING, recreate it first"))
        print(f"   or from a terminal:")
        if not live:
            print(f"     mkdir -p {cwd}")
        print(f"     cd {cwd} && claude --resume {sid}\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Rename a Claude Code session by ID, wherever its transcript lives.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    ap.add_argument("session_id", nargs="?", help="session UUID")
    ap.add_argument("title", nargs="?", help="new title")
    ap.add_argument("--where", nargs="?", const="", metavar="SEARCH",
                    help="show titled sessions and how to reopen them")
    ap.add_argument("--self", dest="use_self", action="store_true",
                    help=f"use the current session (id from ${SELF_ENV}); exit {EXIT_SKIP} if unset")
    ap.add_argument("--show", action="store_true",
                    help="print the session's current title, or (none); read-only")
    ap.add_argument("--heal-file", metavar="TRANSCRIPT",
                    help="re-append the last custom title if a newer automatic title hides it")
    ap.add_argument("--list-orphans", action="store_true", help="show misrouted title stubs")
    ap.add_argument("--repair-orphans", action="store_true", help="reattach stub titles to their transcripts")
    ap.add_argument("--apply", action="store_true", help="write changes (default is a dry run)")
    ap.add_argument("--projects-dir", metavar="DIR",
                    help="projects folder to use (default: ~/.claude/projects, "
                         "or $CLAUDE_CONFIG_DIR/projects)")
    args = ap.parse_args(argv)

    if args.projects_dir:
        configure(Path(args.projects_dir))

    if args.heal_file:
        return heal_file(Path(args.heal_file))

    if args.use_self and not self_id():
        print(f"skip: {SELF_ENV} not set", file=sys.stderr)
        return EXIT_SKIP

    if not PROJECTS.is_dir():
        print(f"error: {PROJECTS} not found", file=sys.stderr)
        return 1

    if args.use_self or args.show:
        positional = [a for a in (args.session_id, args.title) if a]
        if args.use_self:
            sid = self_id()
            if not sid:
                print(f"skip: {SELF_ENV} not set", file=sys.stderr)
                return EXIT_SKIP
            if args.show:
                if positional:
                    print("error: --show --self takes no other arguments", file=sys.stderr)
                    return 2
                return show(sid)
            if len(positional) != 1:
                print('error: --self needs exactly one title: --self "Title"', file=sys.stderr)
                return 2
            return rename(sid, positional[0])
        if len(positional) != 1:
            print("error: --show needs one session id (or --self)", file=sys.stderr)
            return 2
        return show(positional[0])

    if args.where is not None:
        return where(args.where or None)

    if args.list_orphans:
        stubs = orphans()
        if not stubs:
            print("no orphaned title stubs found")
            return 0
        for s in stubs:
            real = next((t for t in find(s.path.stem) if t.messages), None)
            loc = f"{real.path.parent.name} ({real.messages} msgs)" if real else "NOT FOUND"
            print(f'{s.path.stem}  "{s.title}"\n   real transcript: {loc}')
        return 0

    if args.repair_orphans:
        return repair(apply=args.apply)

    if not args.session_id or not args.title:
        ap.print_usage(sys.stderr)
        print("error: need <session-id> and <title>, or --list-orphans / --repair-orphans", file=sys.stderr)
        return 2

    return rename(args.session_id, args.title)


if __name__ == "__main__":
    sys.exit(main())
