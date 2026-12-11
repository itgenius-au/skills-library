#!/usr/bin/env python3
"""Remove classified worktrees, one approved batch at a time. Dry run unless --execute.

Usage:
  clean_worktrees.py --tsv classify.tsv --batch A|B|C|D --protect SWEEP.json [--exclude FILE] [--execute]
  clean_worktrees.py --tsv classify.tsv --batch DIRTY --protect SWEEP.json --approved FILE [--execute]

  A      MERGED-ancestor      git worktree remove, then git branch -d (lowercase), unless the
                              branch is the default branch, a long-lived or backup branch, or under 30 days old
  B      MERGED-lines-landed  remove the worktree, keep the branch
  C      LOCAL-ONLY-work      DRY RUN ONLY (--execute exits 2): lists the paths a push to
                              sync-backup/<branch>-<user>-<YYYYMMDD> would publish (WOULD-PUBLISH)
                              and the sensitive-file, CI and approval verdicts
  D      pushed-unmerged      remove the worktree, keep the branch
  DIRTY  DIRTY-review         only the paths in --approved, and only when every dirty file on
                              disk equals the default branch in content and mode, and its index
                              entry equals the default branch or HEAD. DRY RUN ONLY (--execute
                              exits 2): prints the per-file proof; decide by hand (SKILL.md Phase 4)

  --exclude FILE     worktree paths the user struck from the batch, one per line. A path that
                     is not in the batch is a usage error (a typo must not remove the item).
  --approved FILE    DIRTY only: the worktree paths the user approved, one per line
  --fresh-days N     keep any worktree whose transcript, HEAD commit or creation is newer than
                     N days (default 7), in every batch
  --allow-publish    batch C dry run only: show the verdict as if the publish were approved
                     (without it every C row reads KEEP "publish not approved"). It never
                     enables a push: batch C cannot run with --execute.
  --allow-ignored    remove even when the worktree holds ignored non-cache files (only after
                     the user saw the list of those files)
  --protect FILE     live-session list (same formats as classify_worktrees.py); checked again.
                     Required, or --no-protect-list when no other session can be open.
  --log FILE         appended, one line per action (default: <tsv>.clean.log)
  --user NAME  --date YYYYMMDD   parts of the backup branch name (default: this user, today)
  --max-age-hours N  refuse a table older than this (default 24)
  --claude-dir DIR   --live-minutes N

The script fetches origin once per repo, then checks each item again right before its removal:
the folder is a registered, unlocked worktree, HEAD is the classified commit, nothing is dirty
or hidden, no ignored data, no live transcript or process, no rebase/merge/cherry-pick/revert/
bisect in progress, nothing is fresh, and the batch's own proof still holds against the fresh
origin state. A detached HEAD stays in batches B and DIRTY unless it is on the default branch.
A worktree is never removed with force. No branch is deleted outside batch A, and never
the default branch, a long-lived branch (staging, develop, production, main, master), or a
sync-backup/, backup/ or release/ branch.

The first FAIL under --execute stops the run: the rows not processed are listed (exit 1).

Exit 0: every item of the batch was removed (or would be), or was already gone. Exit 1: at
least one item was kept or failed; each is listed. Exit 2: usage or read error, nothing done.
"""
import argparse
import datetime
import fnmatch
import getpass
import os
import re
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import spring_lib as lib  # noqa: E402

try:                              # optional: without it the workflow check uses a stricter line parser
    import yaml as _yaml
except ImportError:
    _yaml = None

BRANCH_FRESH_DAYS = 30      # batch A keeps a merged branch whose last commit is newer
BATCH_VERDICT = {"A": "MERGED-ancestor", "B": "MERGED-lines-landed", "C": "LOCAL-ONLY-work",
                 "D": "pushed-unmerged", "DIRTY": "DIRTY-review"}


class Keep(Exception):
    """This item stays. The message says why."""


def read_tsv(path):
    with open(path, encoding="utf-8", newline="") as fh:
        lines = fh.read().split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    if not lines or lines[0].split("\t") != lib.TSV_COLUMNS:
        raise ValueError("not a classify_worktrees.py table (header mismatch)")
    rows = []
    for n, line in enumerate(lines[1:], 2):
        cells = line.split("\t")
        if len(cells) != len(lib.TSV_COLUMNS):
            raise ValueError("line %d has %d columns, expected %d" % (n, len(cells), len(lib.TSV_COLUMNS)))
        rows.append(dict(zip(lib.TSV_COLUMNS, cells)))
    return rows


def read_paths(path):
    with open(path, encoding="utf-8") as fh:
        out = [l.strip().rstrip("/") for l in fh if l.strip() and not l.strip().startswith("#")]
    for p in out:
        if not os.path.isabs(p):
            raise ValueError("not an absolute path: %r" % p[:80])
    return out


def remote_still_holds(wt):
    """True when a remote branch that contains HEAD still exists on the remote at the SHA the
    local tracking ref shows. A stale tracking ref (branch deleted on the remote) is not proof."""
    for ref in lib.remote_refs_containing(wt):
        remote, _, name = ref[len("refs/remotes/"):].partition("/")
        _, local = lib.git(wt, "rev-parse", "--verify", ref)
        _, out = lib.git(wt, "ls-remote", remote, "refs/heads/" + name, timeout=120)
        if out.split()[:1] == [local.strip()]:
            return True
    return False


def backup_name(branch, head, user, date):
    base = branch.replace("/", "-") if branch != "(detached)" else "detached-" + head[:12]
    return "sync-backup/%s-%s-%s" % (base, re.sub(r"[^A-Za-z0-9._-]", "-", user), date)


def _entry(wt, source, path):
    """(mode, blob) of path in a commit (source = a ref) or in the index (source = None).
    None when the path is not there. Raises Keep on an unmerged index entry."""
    if source is None:
        _, out = lib.git(wt, "--literal-pathspecs", "ls-files", "-s", "-z", "--", path, strict=True)
    else:
        _, out = lib.git(wt, "--literal-pathspecs", "ls-tree", "-z", source, "--", path)
    lines = [l for l in out.split("\0") if l]
    if not lines:
        return None
    if len(lines) > 1:
        raise Keep("%s has more than one entry (a merge conflict, or a folder): not provable" % path)
    meta = lines[0].split("\t", 1)[0].split()
    return (meta[0], meta[1]) if source is None else (meta[0], meta[2])


def dirty_proof(wt, default):
    """Proof lines for the DIRTY batch. Raises Keep unless EVERY dirty path is the same on the
    default branch: the file on disk (content and mode), or its absence. The index is a second
    copy: its entry must equal the default branch or HEAD (HEAD is proven kept separately)."""
    _, out = lib.git(wt, "status", "--porcelain", "-z", "--untracked-files=all",
                      "--ignore-submodules=none", strict=True)
    entries = [e for e in out.split("\0") if e]
    proof = []
    for entry in entries:
        xy, path = entry[:2], entry[3:]
        if "R" in xy or "C" in xy or "U" in xy:
            raise Keep("a rename, copy or conflict is staged (%s): not provable" % path)
        full = os.path.join(wt, path)
        if os.path.islink(full) or (os.path.exists(full) and not os.path.isfile(full)):
            raise Keep("%s is not a regular file: not provable" % path)
        base, head, index = _entry(wt, default, path), _entry(wt, "HEAD", path), _entry(wt, None, path)
        if any(e is not None and e[0] == "160000" for e in (base, head, index)):
            raise Keep("%s is a submodule (gitlink): its state is not provable" % path)
        if index not in (base, head):
            raise Keep("%s has a staged change (content, mode or deletion) that is not on %s" % (path, default))
        if os.path.isfile(full):
            _, here = lib.git(wt, "hash-object", "--", path)
            mode = "100755" if os.stat(full).st_mode & 0o111 else "100644"
            if base != (mode, here.strip()):
                raise Keep("%s differs from %s in content or mode (or is not there)" % (path, default))
            proof.append("%s identical on %s (blob %s, mode %s)" % (path, default, here.strip()[:12], mode))
        else:
            if base is not None:
                raise Keep("%s is deleted here but still on %s" % (path, default))
            proof.append("%s deleted here and absent on %s" % (path, default))
    if not proof:
        raise Keep("no dirty file found: classify again")
    return proof


SENSITIVE_PATTERNS = (".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*",
                      "*credential*", "*secret*", "*service-account*.json")


def sensitive_path(path):
    base = path.rsplit("/", 1)[-1].lower()
    return any(fnmatch.fnmatchcase(base, pat) for pat in SENSITIVE_PATTERNS)


def _unquote(v):
    return v.strip().strip("'\"").strip()


def _split_flow(v):
    """Items of a single-line YAML flow list: '[a, "b"]' -> ['a', 'b']."""
    v = v.strip()
    if v.startswith("[") and v.endswith("]"):
        v = v[1:-1]
    return [_unquote(x) for x in v.split(",") if _unquote(x)]


def _strip_comment(line):
    return re.sub(r"(^|\s)#.*$", "", line).rstrip()


def _indent(line):
    return len(line) - len(line.lstrip(" "))


def _block_items(lines):
    """'- x' items of a block list."""
    return [_unquote(l.strip()[1:]) for l in lines if l.strip().startswith("-")]


def pattern_matches(pat, name):
    """Does a GitHub branch filter pattern match name? ValueError for a form that is not safely
    convertible (a negation, `?`, `+`, a character class): the caller treats that as a problem."""
    if pat.startswith("!"):
        raise ValueError("negated pattern %r" % pat)
    out, i = [], 0
    while i < len(pat):
        c = pat[i]
        if c == "*":
            if pat[i:i + 2] == "**":
                if i + 2 != len(pat):       # `**/x`, `a/**/*`: GitHub's matching differs; not converted
                    raise ValueError("pattern %r has ** that is not last" % pat)
                out.append(".*")
                i += 1
            else:
                out.append("[^/]*")
        elif c in "?+[]":   # GitHub's ? and + quantify the previous character: not converted
            raise ValueError("pattern %r uses %r" % (pat, c))
        else:
            out.append(re.escape(c))
        i += 1
    return re.fullmatch("".join(out), name) is not None


def _filter_problem(branches, ignore, name):
    """Problem text, or '' when a push filter keeps CI off the backup branch `name`."""
    if branches is None and ignore is None:
        return "`push` trigger with no branches filter"
    try:
        if branches is not None:
            if not branches:
                return "`push` has an empty branches filter"
            for pat in branches:
                if pattern_matches(pat, name):
                    return "`push` branches filter %r matches %s" % (pat, name)
            return ""
        if not ignore:
            return "`push` has an empty branches-ignore filter"
        if any([pattern_matches(pat, name) for pat in ignore]):
            return ""
        return "`push` branches-ignore does not exclude %s" % name
    except ValueError as e:
        return "cannot read a branch filter (%s)" % e


def _yaml_problem(text, name):
    try:
        data = _yaml.safe_load(text)
    except Exception as e:                      # any parse failure fails closed
        return "cannot parse the YAML (%s)" % str(e).splitlines()[0][:80]
    if not isinstance(data, dict):
        return "cannot parse: not a mapping"
    if "on" in data:                            # PyYAML reads a bare `on` key as True
        on = data["on"]
    elif True in data:
        on = data[True]
    else:
        return "no `on:` found: cannot parse"
    if isinstance(on, str):
        events = {on: None}
    elif isinstance(on, list) and all(isinstance(x, str) for x in on):
        events = dict.fromkeys(on)
    elif isinstance(on, dict) and all(isinstance(k, str) for k in on):
        events = on
    else:
        return "cannot parse the `on:` value"
    if "create" in events:
        return "`create` trigger"
    if "push" not in events:
        return ""
    push = events["push"]
    if not isinstance(push, dict):
        return "unfiltered `push` trigger"
    lists = {}
    for key in ("branches", "branches-ignore"):
        v = push.get(key)
        if v is not None and isinstance(v, str):
            v = [v]
        if v is not None and not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
            return "cannot parse the `push` %s filter" % key
        lists[key] = v
    return _filter_problem(lists["branches"], lists["branches-ignore"], name)


def _plain_value(v):
    """A one-line plain or quoted scalar, else ValueError: a block scalar (> |), an anchor, alias,
    tag, `?` key, map, an unclosed flow list or quote, or a `key: value` pair is not read."""
    v = v.strip()
    if not v or v[0] in ">|&*!?{":
        raise ValueError("a form the line parser does not read: %r" % v[:20])
    if v[0] == "[":
        if not v.endswith("]") or v.count("[") != 1:
            raise ValueError("a list that spans lines")
    elif v[0] in "'\"" and (len(v) < 2 or v[-1] != v[0]):
        raise ValueError("a quoted value that spans lines")
    elif ": " in v:
        raise ValueError("a mapping where a pattern was expected")
    return v


def _key_values(block, key):
    """Values of `key:` in a block of lines; None when the key is absent. ValueError when the
    value is a form this parser does not fully understand."""
    for i, l in enumerate(block):
        m = re.match(r"\s*%s\s*:\s*(.*)$" % re.escape(key), l)
        if not m:
            continue
        ind = _indent(l)
        v = m.group(1).strip()
        following = block[i + 1:]
        if v:
            v = _plain_value(v)
            if following and _indent(following[0]) > ind:
                raise ValueError("%s: a value with a continuation line" % key)
            return _split_flow(v) if v.startswith("[") else [_unquote(v)]
        sub = []
        for nxt in following:
            if _indent(nxt) <= ind and not nxt.strip().startswith("-"):
                break
            sub.append(nxt)
        items, item_indent = [], None
        for nl in sub:
            if not nl.strip().startswith("-"):
                raise ValueError("%s: a list item with a continuation line" % key)
            item_indent = _indent(nl) if item_indent is None else item_indent
            if _indent(nl) != item_indent:
                raise ValueError("%s: a nested list" % key)
            items.append(_unquote(_plain_value(nl.strip()[1:])))
        return items
    return None


def _line_problem(text, name):
    """The no-PyYAML parser. It reads only a one-line scalar, a one-line flow list, a block list
    of names, or a block mapping; any other trigger form is a problem (fail closed)."""
    lines = [_strip_comment(l) for l in text.splitlines()]
    lines = [l for l in lines if l.strip() and l.strip() != "---"]
    top, rest = None, ""
    for i, l in enumerate(lines):
        m = re.match(r"""^["']?on["']?\s*:\s*(.*)$""", l)
        if m and _indent(l) == 0:
            top, rest = i, m.group(1).strip()
            break
    if top is None:
        return "no top-level `on:` found: cannot parse"
    block = []
    for l in lines[top + 1:]:
        if _indent(l) == 0 and not l.strip().startswith("-"):
            break
        block.append(l)
    if rest:
        if rest[0] in "{|>&*!?" or (rest.startswith("[") and (not rest.endswith("]") or rest.count("[") != 1)):
            return "cannot parse the `on:` value (a form the line parser does not read)"
        names = _split_flow(rest) if rest.startswith("[") else [_unquote(rest)]
        if "create" in names:
            return "`create` trigger"
        return "unfiltered `push` trigger" if "push" in names else ""
    if not block:
        return "cannot parse the `on:` block"
    if block[0].strip().startswith("-"):
        names = _block_items(block)
        if any(not n or ":" in n or n[0] in "[{&*!|>?" for n in names) or len(names) != len(block):
            return "cannot parse the `on:` list"
        if "create" in names:
            return "`create` trigger"
        return "unfiltered `push` trigger" if "push" in names else ""
    child, events, cur = _indent(block[0]), {}, None
    for l in block:
        if _indent(l) < child:
            return "cannot parse the `on:` block"
        if _indent(l) == child and not l.strip().startswith("-"):
            m = re.match(r"([\w.-]+|['\"][^'\"]+['\"])\s*:\s*(.*)$", l.strip())
            if not m:
                return "cannot parse the `on:` block"
            cur = _unquote(m.group(1))
            events[cur] = (m.group(2).strip(), [])
        elif cur is not None:
            events[cur][1].append(l)
        else:
            return "cannot parse the `on:` block"
    if "create" in events:
        return "`create` trigger"
    if "push" not in events:
        return ""
    inline, sub = events["push"]
    if inline:
        return "cannot parse the push trigger (a value on the same line)"
    if not sub:
        return "unfiltered `push` trigger"
    try:
        return _filter_problem(_key_values(sub, "branches"), _key_values(sub, "branches-ignore"), name)
    except ValueError as e:
        return "cannot parse the push filter (%s)" % e


def workflow_problem(text, name):
    """Why this workflow could start CI on a push of the backup branch `name`, or '' when it
    cannot. PyYAML when it is installed, else a conservative line parser."""
    return _yaml_problem(text, name) if _yaml is not None else _line_problem(text, name)


def workflow_keep(wt, name):
    """Raises Keep when a workflow at HEAD could start CI on a push of the branch `name`."""
    _, out = lib.git(wt, "ls-tree", "-r", "-z", "--name-only", "HEAD", "--", ".github/workflows", strict=True)
    for path in [p for p in out.split("\0") if p]:
        if not re.fullmatch(r"\.github/workflows/[^/]+\.ya?ml", path):
            continue
        _, text = lib.git(wt, "show", "HEAD:" + path, strict=True)
        why = workflow_problem(text, name)
        if why:
            raise Keep("push would start CI: %s (%s)" % (path, why))


def current_registry(repo):
    """The repo's linked worktrees as git lists them NOW (never cached between items)."""
    return {os.path.realpath(w["path"]): w for w in lib.list_worktrees(repo)}


def local_checks(row, batch, opts, default):
    """The local safety checks for one row (identity, liveness, dirty, hidden, sequencer, ignored
    data, freshness, detached rule). Returns HEAD. Raises Keep. Run once up front and again right
    before the removal, because the batch's own step (the lines check) takes time.
    default is the repo's own default branch, read after a fresh fetch, never the table's."""
    wt, repo = row["path"], row["repo_dir"]
    if default != row["default"]:
        raise Keep("the default branch is %s, but the table says %s: classify again" % (default, row["default"]))
    reg = current_registry(repo).get(os.path.realpath(wt))
    if reg is None:
        raise Keep("not a registered linked worktree of %s" % repo)
    if reg["locked"]:
        raise Keep("locked")
    if lib.is_protected(wt, opts.protect_set):
        raise Keep("a live session holds it (protect list)")
    head = lib.head_sha(wt)
    if head != row["head"] or reg["head"] != row["head"]:
        raise Keep("HEAD moved since the classification (%s, was %s)" % (head[:12], row["head"][:12]))
    branch = reg["branch"].replace("refs/heads/", "", 1) or "(detached)"
    if branch != row["branch"]:
        raise Keep("branch changed since the classification (%s, was %s)" % (branch, row["branch"]))
    if branch == "(detached)" and batch in ("B", "DIRTY") and not lib.is_ancestor(wt, "HEAD", default):
        raise Keep("detached HEAD: its commits have no other pointer")
    hidden = lib.hidden_files(wt)
    if hidden:
        raise Keep("hidden edits possible: %d file(s) marked skip-worktree or assume-unchanged" % len(hidden))
    seq = lib.sequencer_state(wt)
    if seq:
        raise Keep("in progress: " + "+".join(seq))
    dirty = lib.dirty_entries(wt)
    if batch != "DIRTY" and dirty:
        raise Keep("now dirty (%d)" % len(dirty))
    ignored = lib.ignored_data(wt)
    if ignored and not opts.allow_ignored:
        raise Keep("ignored non-cache files (%d, first: %s): list them for the user, then --allow-ignored"
                   % (len(ignored), ignored[0]))
    age = lib.transcript_age(opts.claude_dir, wt, time.time())
    if age is not None and age < opts.live_minutes * 60:
        raise Keep("live transcript (%d s old)" % age)
    pids = lib.processes_on(wt, lib.process_table())
    if pids:
        raise Keep("process attached (pid %s)" % pids[0])
    # Fresh work is kept in every batch. An age that cannot be read is a Keep, never a pass.
    limit, now = opts.fresh_days * 86400, time.time()
    try:
        ages = [("transcript", age), ("HEAD commit", lib.commit_age(wt, "HEAD", now)),
                ("worktree creation", lib.created_age(wt, now))]
    except (lib.GitError, OSError, ValueError) as e:
        raise Keep("fresh check failed (%s): kept" % e)
    for what, a in ages:
        if a is not None and a < limit:
            raise Keep("fresh: %s is %.1f days old, under %g days" % (what, a / 86400, opts.fresh_days))
    return head


def check_item(row, batch, opts, default):
    """Every re-check for one row. Returns (head, proof lines). Raises Keep."""
    wt = row["path"]
    head = local_checks(row, batch, opts, default)
    proof = []
    if batch == "A":
        if not lib.is_ancestor(wt, "HEAD", default):
            raise Keep("HEAD is no longer an ancestor of %s" % default)
    elif batch == "B":
        if lib.run_lines_check(opts.added_lines_check, wt, default) != "landed":
            raise Keep("added-lines check no longer says landed")
    elif batch == "D":
        if not remote_still_holds(wt):
            raise Keep("no origin branch holds HEAD now (the remote changed): classify again")
    elif batch == "DIRTY":
        if not (lib.is_ancestor(wt, "HEAD", default) or remote_still_holds(wt)):
            raise Keep("HEAD has commits that are not on origin: they need a backup first, so this item stays")
        proof = dirty_proof(wt, default)
    return head, proof


def publish_check(row, head, name, opts, say):
    """Batch C pushes local-only commits to origin: list what would be published, then refuse
    secrets, a push that would start CI, and any push the user has not approved."""
    wt, default = row["path"], row["default"]
    _, out = lib.git(wt, "log", "-m", "--name-only", "-z", "--format=", default + "..HEAD", strict=True)
    paths = list(dict.fromkeys(p.strip("\n") for p in out.split("\0") if p.strip("\n")))
    for p in paths:
        say("WOULD-PUBLISH", row, head, p)
    for p in paths:
        if sensitive_path(p):
            raise Keep("sensitive file: %s; use a restricted bundle (machine-wide-sweep section 3)" % p)
    workflow_keep(wt, name)
    if not opts.allow_publish:
        raise Keep("publish not approved: re-run with --allow-publish after the user saw the WOULD-PUBLISH list")


def upstream_problem(repo, br, default):
    """'' when batch A may delete the label with no archive (spring-clean.md step 4): its upstream
    is origin/<default>, or its upstream is gone (the caller already proved every commit is on
    the default branch). Otherwise the reason it stays; a read error keeps it too."""
    try:
        _, out = lib.git(repo, "for-each-ref", "--format=%(upstream:short)%09%(upstream:track)",
                         "refs/heads/" + br, strict=True)
    except lib.GitError as e:
        return "cannot read the branch's upstream: %s" % e
    up, _, track = out.rstrip("\n").partition("\t")
    if up == default or track.strip() == "[gone]":
        return ""
    if not up:
        return "branch has no upstream: delete it through the spring-clean cohorts (archive first)"
    return "branch tracks %s, not %s: delete it through the spring-clean cohorts (archive first)" % (up, default)


def remove_state(repo, wt):
    """What a failed `git worktree remove` left behind, from git's list and the folder itself."""
    try:
        registered = os.path.realpath(wt) in {os.path.realpath(w["path"]) for w in lib.list_worktrees(repo)}
        if not os.path.isdir(wt):
            return "folder gone"
        entries = os.listdir(wt)
        if registered:
            if len(entries) <= 1:
                return "still registered; folder emptied (%d entries left): check it before use" % len(entries)
            return "still registered; folder remains, integrity unknown"
        return "no longer registered, folder left with %d entries (needs rmdir)" % len(entries)
    except (lib.GitError, OSError) as e:
        return "state unknown (%s)" % e


def backup_check(row, head, opts, say):
    """Batch C dry run: the backup branch name must be valid and new on origin, and the publish
    check must pass. Nothing is written to origin. Returns a detail line."""
    wt = row["path"]
    name = backup_name(row["branch"], head, opts.user, opts.date)
    rc, _ = lib.git(wt, "check-ref-format", "--branch", name, ok=(0, 1, 128))
    if rc != 0:
        raise Keep("cannot build a valid backup branch name (%s)" % name)
    _, out = lib.git(wt, "ls-remote", "origin", "refs/heads/" + name, timeout=120)
    existing = out.split()[0] if out.split() else ""
    if existing == head:
        raise Keep("backup %s already exists at HEAD (an earlier run): the work is on origin. "
                   "Classify again; the row then reads pushed-unmerged (batch D)" % name)
    if existing:
        raise Keep("backup %s already exists at another commit; not overwritten" % name)
    publish_check(row, head, name, opts, say)
    return "would push origin/%s" % name


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tsv", required=True)
    ap.add_argument("--batch", required=True)
    ap.add_argument("--exclude")
    ap.add_argument("--approved")
    ap.add_argument("--execute", action="store_true")
    ap.add_argument("--allow-ignored", action="store_true")
    ap.add_argument("--allow-publish", action="store_true")
    ap.add_argument("--fresh-days", type=float, default=7)
    ap.add_argument("--protect")
    ap.add_argument("--no-protect-list", action="store_true")
    ap.add_argument("--log")
    ap.add_argument("--user", default=None)
    ap.add_argument("--date", default=None)
    ap.add_argument("--max-age-hours", type=float, default=24)
    ap.add_argument("--added-lines-check", default=lib.default_lines_check())
    ap.add_argument("--claude-dir", default=os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude"))
    ap.add_argument("--live-minutes", type=float, default=10)
    opts = ap.parse_args(argv)

    def usage(msg):
        print("clean_worktrees: " + msg, file=sys.stderr)
        return 2

    batch = opts.batch.upper()
    if batch not in BATCH_VERDICT:
        return usage("--batch must be A, B, C, D or DIRTY")
    if opts.execute and batch in ("C", "DIRTY"):
        return usage("batch %s runs as a dry run only: back up local-only work as machine-wide-sweep section 3 "
                     "says, and decide dirty worktrees by hand (SKILL.md Phase 4); the dry run lists the "
                     "WOULD-PUBLISH paths and the dirty-file proofs to help" % batch)
    if (batch == "DIRTY") != bool(opts.approved):
        return usage("--approved FILE goes with --batch DIRTY, and DIRTY needs it")
    if batch == "DIRTY" and opts.exclude:
        return usage("DIRTY takes --approved, not --exclude")
    if bool(opts.protect) == bool(opts.no_protect_list):
        return usage("give --protect FILE (the session sweep), or --no-protect-list, not both and not neither")
    try:
        rows = read_tsv(opts.tsv)
        age_h = (time.time() - os.path.getmtime(opts.tsv)) / 3600
        exclude = set(read_paths(opts.exclude)) if opts.exclude else set()
        approved = set(read_paths(opts.approved)) if opts.approved else set()
        opts.protect_set, warnings = lib.load_protect(opts.protect) if opts.protect else (set(), [])
        for w in warnings:
            print("WARNING: " + w, file=sys.stderr)
        if opts.protect and not opts.protect_set:
            print("WARNING: protect list holds 0 paths", file=sys.stderr)
    except (OSError, ValueError) as e:
        return usage("cannot read the input: %s" % e)
    if age_h > opts.max_age_hours:
        return usage("the table is %.0f hours old (limit %.0f): classify again" % (age_h, opts.max_age_hours))
    if batch == "B" and not os.path.isfile(opts.added_lines_check):
        return usage("added-lines-check.sh not found at %s" % opts.added_lines_check)
    opts.user = opts.user or getpass.getuser()
    opts.date = opts.date or datetime.date.today().strftime("%Y%m%d")
    if not re.fullmatch(r"\d{8}", opts.date):
        return usage("--date must be YYYYMMDD")

    todo = [r for r in rows if r["verdict"] == BATCH_VERDICT[batch]]
    in_batch = {r["path"].rstrip("/") for r in todo}
    for label, given in (("--exclude", exclude), ("--approved", approved)):
        stray = sorted(given - in_batch)
        if stray:
            return usage("%s names a path that is not a %s row: %s" % (label, BATCH_VERDICT[batch], stray[0]))
    if batch == "DIRTY":
        todo = [r for r in todo if r["path"].rstrip("/") in approved]
    else:
        todo = [r for r in todo if r["path"].rstrip("/") not in exclude]

    log_path = opts.log or opts.tsv + ".clean.log"
    try:
        log = open(log_path, "a", encoding="utf-8")
    except OSError as e:
        return usage("cannot open the log %s: %s" % (log_path, e))

    def say(action, row, sha, detail=""):
        line = "\t".join([action, row["repo"], row["path"], row["branch"], sha or "-", lib.clean_field(detail)])
        print(line)
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            log.write("%s\t%s\t%s\n" % (stamp, "exec" if opts.execute else "dry", line))
            log.flush()
        except OSError as e:
            print("WARNING: could not write the log line above to %s: %s" % (log_path, e), file=sys.stderr)

    print("# batch %s (%s): %d item(s), %s" % (batch, BATCH_VERDICT[batch], len(todo),
                                              "EXECUTE" if opts.execute else "dry run, nothing changes"))
    done, kept, repo_state, now = 0, [], {}, time.time()
    failed, unprocessed = False, []

    def repo_info(repo):
        """The default branch after ONE fresh fetch per repo; errors are kept. The worktree list is
        not cached: every item reads it again."""
        if repo not in repo_state:
            try:
                lib.git(repo, "fetch", "--quiet", "--prune", "origin", timeout=600, optional_locks=True)
                repo_state[repo] = lib.default_branch(repo)
            except lib.GitError as e:
                repo_state[repo] = e
        if isinstance(repo_state[repo], Exception):
            raise repo_state[repo]
        return repo_state[repo]

    for row in todo:
        if failed:                    # the first FAIL stops the run: something is wrong, look first
            unprocessed.append(row)
            continue
        wt, repo = row["path"], row["repo_dir"]
        head, removed = "", False
        try:
            default = repo_info(repo)
            if not os.path.isdir(wt):
                if os.path.realpath(wt) in current_registry(repo):
                    raise Keep("folder is gone but git still lists it: run `git worktree prune` in the repo yourself")
                say("GONE", row, row["head"], "already removed")
                done += 1
                continue
            head, proof = check_item(row, batch, opts, default)
            for p in proof:
                say("PROOF", row, head, p)
            if batch == "C":
                say("WOULD-BACKUP", row, head, backup_check(row, head, opts, say))
            if local_checks(row, batch, opts, default) != head:     # the lines check took time: look again
                raise Keep("HEAD moved during the batch steps")
            if not opts.execute:
                say("WOULD-REMOVE", row, head, "dry run only: decide by hand" if batch in ("C", "DIRTY") else "")
                done += 1
                continue
            cmd = ["worktree", "remove", wt]
            try:
                lib.git(repo, *cmd, optional_locks=True)
            except lib.GitError as e:
                state = remove_state(repo, wt)
                say("FAIL", row, head, "git worktree remove failed (nothing was forced); %s: %s" % (state, e))
                kept.append((row, "remove failed; " + state))
                failed = opts.execute
                continue
            removed = True
            say("REMOVED", row, head)
            done += 1
            if batch == "A" and row["branch"] != "(detached)":
                br = row["branch"]
                why = ""
                if br.startswith(lib.KEPT_BRANCH_PREFIXES) or br in lib.PROTECTED_BRANCH_NAMES \
                        or br == default.split("/", 1)[-1]:
                    say("BRANCH-STAYS", row, head, "by rule: the default, long-lived (staging, develop, production, "
                        "main, master), release and backup branches are never deleted")
                    continue
                elif not lib.is_ancestor(repo, "refs/heads/" + br, default):
                    why = "branch is not an ancestor of %s" % default
                elif lib.commit_age(repo, "refs/heads/" + br, now) < BRANCH_FRESH_DAYS * 86400:
                    say("BRANCH-FRESH", row, head, "branch kept: its last commit is under %d days old "
                        "(the pick-up window)" % BRANCH_FRESH_DAYS)
                    continue
                elif upstream_problem(repo, br, default):
                    why = upstream_problem(repo, br, default)
                else:
                    rc, _ = lib.git(repo, "branch", "-d", "--", br, ok=(0, 1), optional_locks=True)
                    if rc != 0:
                        why = "git branch -d refused (not merged into the main checkout's HEAD or its upstream)"
                if why:
                    say("BRANCH-KEPT", row, head, why)
                    kept.append((row, "worktree removed; branch kept: " + why))
                else:
                    say("BRANCH-DELETED", row, head, "restore: git branch %s %s" % (br, head))
        except Keep as e:
            say("KEEP", row, head or row["head"], str(e))
            kept.append((row, str(e)))
        except (lib.GitError, lib.LivenessError, OSError) as e:
            if removed:
                say("FAIL", row, head, "the worktree WAS removed, then the branch step failed (branch kept): %s" % e)
                kept.append((row, "worktree removed; branch step failed"))
                failed = opts.execute
            else:
                say("FAIL", row, head or row["head"], "a check failed before any change; nothing removed: %s" % e)
                kept.append((row, "check failed"))
                failed = opts.execute
    log.close()
    print("# %s: %d   kept or failed: %d   log: %s"
          % ("removed or already gone" if opts.execute else "would remove", done, len(kept), log_path))
    for row, why in kept:
        print("#   kept: %s  (%s)" % (row["path"], why))
    if unprocessed:
        print("STOPPED: %d rows not processed" % len(unprocessed))
        for row in unprocessed:
            print("#   not processed: %s" % row["path"])
    return 1 if kept or unprocessed else 0


if __name__ == "__main__":
    sys.exit(main())
