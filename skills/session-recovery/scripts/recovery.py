#!/usr/bin/env python3
"""Reconnect offline claude.ai sessions that were backed by VM background jobs.

Subcommands: inventory, queue-check, resume, read, last-reply, wrap-wait, pin, unpin, and for a
host-managed session whose environment is gone: resume-transcript, job-states, find-transcript; and
start (a NEW named, bridged background session from a brief file).
Settings come from an optional ~/.claude/session-recovery.config.json
(CLAUDE_CONFIG_DIR moves the .claude dir, SESSION_RECOVERY_CONFIG names another config file); every key
has a default, so no config is needed. State lives in --work DIR. Stdlib only.

resume-transcript carries the session's own last permissionMode from its transcript into the new job
as --permission-mode and prints a MODE line (--permission-mode none passes no flag). resume passes no
mode flag unless asked (--permission-mode transcript or a mode).
"""
import argparse
import datetime as dt
import glob
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, "..", "references", "review-prompt.md")
PICKUP_TEMPLATE = os.path.join(HERE, "..", "references", "pickup-prompt.md")
DEFAULT_MARK = "RECOVERY REVIEW v1"
# claude.ai stamps updated_at ~8 h (28,800 s) after the last local entry when it
# retires an idle session. A gap in this band is consistent with that stamp; it is a
# timestamp heuristic, not proof the queue is empty. Above it, a message may be queued.
# Below it, the session went offline with no retirement stamp, or the saved inventory
# is older than the transcript.
GAP_MIN_S = 28500
GAP_THRESHOLD_S = 29100
WRAP_DONE = "Session Wrap done"
WRAP_ARCHIVE = "You can archive this conversation now."
WRAP_NOT_READY = "Not ready to archive:"
WRAP_FRESH = "Next session starts fresh."
WRAP_HELD = "Reply `go`"  # go-request-allow: old-form parser marker
WRAP_HELD_NEW = "Rep" + 'ly "go"'
POLL_S = 30
PIN_WHY = "recovery-wake"
MEMINFO = "/proc/meminfo"
MIN_MEM_KIB = 2 * 1024 * 1024  # 2 GiB
LOAD_PER_CPU = 3
LINK_WAIT_S = 8
THREAD_URL = "https://claude.ai/code/"


def nudge_text(mark=DEFAULT_MARK, prompt="pickup"):
    if prompt == "pickup":
        return (f"{mark} follow-up: the pickup request was saved for you and should arrive with this wake. "
                f"Run it once. If you did not receive a message starting '{mark}. This session went offline', "
                "reply only 'MISSING PICKUP PROMPT' and stop, without running tools.")
    return (f"{mark} follow-up: the review request was saved for you and should arrive with this wake. "
            f"Run it once. If you did not receive a message starting '{mark}. The user asked the Session "
            "Recovery session', reply only 'MISSING REVIEW PROMPT' and stop, without running tools.")


NUDGE = nudge_text()
MARK = DEFAULT_MARK  # kept for callers that import the default


# ---------- config ----------

def pid_alive(pid):
    """True when a process with this pid runs. /proc where there is one; macOS has none, so signal 0
    there (never on Windows, where os.kill(pid, 0) is not a harmless probe)."""
    if os.name != "posix" or os.path.isdir("/proc/self"):
        return os.path.exists(f"/proc/{pid}")  # /proc/self exists too
    try:
        n = int(pid)
        if n <= 0:
            return False
        os.kill(n, 0)
    except PermissionError:
        return True  # it runs, as another user
    except (OSError, OverflowError, ValueError):
        return False
    return True


def config_dir():
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return os.path.expanduser(env) if env else os.path.expanduser("~/.claude")


def config_path():
    env = os.environ.get("SESSION_RECOVERY_CONFIG")
    return os.path.expanduser(env) if env else os.path.join(config_dir(), "session-recovery.config.json")


def default_config():
    return {
        "work_dir": os.path.join(config_dir(), "session-recovery"),
        "default_cwd": os.path.expanduser("~"),
        "pin_helper": os.path.join(HERE, "session_pin.py"),
        "pin_cap": 50,
        "review_marker": DEFAULT_MARK,
    }


def load_config():
    """Defaults overlaid with ~/.claude/session-recovery.config.json. A missing file or non-object means
    defaults; an unreadable file warns on stderr and also means defaults."""
    cfg = default_config()
    try:
        raw = json.load(open(config_path()))
    except FileNotFoundError:
        return cfg
    except (OSError, ValueError) as e:
        print(f"warning: ignoring {config_path()} ({type(e).__name__}: {e})", file=sys.stderr)
        return cfg
    if not isinstance(raw, dict):
        return cfg
    for k in ("work_dir", "default_cwd", "pin_helper", "review_marker"):
        if isinstance(raw.get(k), str) and raw[k]:
            cfg[k] = raw[k]
    cap = raw.get("pin_cap")
    if isinstance(cap, int) and not isinstance(cap, bool) and cap > 0:
        cfg["pin_cap"] = cap
    for k in ("work_dir", "default_cwd", "pin_helper"):
        cfg[k] = os.path.expanduser(cfg[k])
    return cfg


def home(p):
    return os.path.expanduser(p)


# ---------- pure helpers ----------

def load_page(path):
    """Return the session list from a page file, raw MCP result text or bare ccr JSON.
    A saved get_session result (one session, no `data` list) returns that one session."""
    raw = open(path).read()
    i = raw.find('{"ccr"')
    if i >= 0:
        obj = json.JSONDecoder().raw_decode(raw[i:])[0]
    else:
        obj = json.loads(raw)
    if isinstance(obj, dict) and "ccr" in obj:
        obj = obj["ccr"]
    if isinstance(obj, dict) and "data" not in obj and "id" in obj:
        return [obj]
    return obj.get("data", []) if isinstance(obj, dict) else list(obj)


def load_pages(paths):
    """One record per session id. A later file only fills fields the earlier record lacks (missing, null or
    empty), so a get_session result fills a connection_status a list row lacked, and file order never lets
    a stale file replace a value that is present."""
    out, by_id = [], {}
    for p in paths:
        for s in load_page(p):
            if s["id"] in by_id:
                rec = by_id[s["id"]]
                for k, v in s.items():
                    if rec.get(k) in (None, ""):
                        rec[k] = v
            else:
                by_id[s["id"]] = dict(s)
                out.append(by_id[s["id"]])
    return out


def suffix(sid):
    return sid.split("_", 1)[1] if "_" in sid else sid


def load_jobs(jobs_glob):
    """Map bridge suffix (cse_<X> -> X) to the job state dict."""
    jobs = {}
    for f in glob.glob(jobs_glob):
        try:
            d = json.load(open(f))
        except Exception:
            continue
        b = d.get("bridgeSessionId") or ""
        if b:
            jobs[suffix(b)] = d
    return jobs


def intent_source(intent):
    return intent.split("for:", 1)[-1].strip()[:60] if "source=" in intent else ""


def worker_state_known(job, is_live):
    """True when this machine can say if the session runs: it has a VM job with an id, and is_live can be trusted."""
    return bool(job and job.get("sessionId") and is_live)


def offline_basis(s, job, is_live=None):
    """Why a non-archived row counts as offline, or None when it does not. `list_sessions` rows can lack
    connection_status: such a row counts only when its VM job has no live worker. is_live=None means
    this machine cannot say, so the row goes to `unknown_rows` instead."""
    status = s.get("connection_status")
    if status == "disconnected":
        return "reported"
    if status or not worker_state_known(job, is_live):
        return None
    return None if is_live(job["sessionId"]) else "no live worker"


def build_rows(sessions, jobs, is_live=None):
    rows = []
    for s in sessions:
        if s.get("session_status") == "SESSION_STATUS_ARCHIVED":
            continue
        j = jobs.get(suffix(s["id"]))
        basis = offline_basis(s, j, is_live)
        if not basis:
            continue
        intent = (j or {}).get("intent", "") or ""
        rows.append({
            "offline_basis": basis,
            "remote": s["id"], "title": s.get("title") or "", "origin": s.get("origin") or "",
            "status": (s.get("session_status") or "")[15:],
            "created": (s.get("created_at") or "")[:16], "updated": (s.get("updated_at") or "")[:16],
            "updated_at": s.get("updated_at"),
            "local": (j or {}).get("sessionId"), "short": (j or {}).get("daemonShort"),
            "state": (j or {}).get("state"), "detail": ((j or {}).get("detail") or "")[:90],
            "cwd": (j or {}).get("cwd"), "source": intent_source(intent), "intent": intent[:160],
        })
    return rows


def unknown_rows(sessions, jobs, is_live):
    """Sessions that are not archived, carry no connection_status, and that this machine cannot decide."""
    return [s for s in sessions
            if s.get("session_status") != "SESSION_STATUS_ARCHIVED" and not s.get("connection_status")
            and not worker_state_known(jobs.get(suffix(s["id"])), is_live)]


def parse_ts(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def gap_seconds(remote_updated, last_local):
    if not remote_updated or not last_local:
        return None
    return (parse_ts(remote_updated) - parse_ts(last_local)).total_seconds()


def gap_flag(gap):
    return "ok" if gap is not None and GAP_MIN_S <= gap <= GAP_THRESHOLD_S else "CHECK"


def fill_prompt(template, dupe_text, mark=DEFAULT_MARK):
    d = f"\nDuplicate group: {dupe_text}\n" if dupe_text else ""
    return template.replace("{DUPES}", d).replace("{MARK}", mark)


def read_jsonl(path):
    out = []
    for line in open(path):
        if line.strip():
            try:
                out.append(json.loads(line))
            except Exception:
                pass
    return out


def user_text(e):
    c = e.get("message", {}).get("content")
    if isinstance(c, str):
        return c
    return " ".join(x.get("text", "") for x in (c or []) if isinstance(x, dict))


def main_thread(entries):
    """Drop subagent (isSidechain) and meta (isMeta) records, the same rule as session-status-sweep and
    session-wrap's session_scan. Without it a delegated subagent's tools and final block read as this session's."""
    return [e for e in entries if not (e.get("isSidechain") or e.get("isMeta"))]


def last_index(entries, pred):
    idx = None
    for i, e in enumerate(entries):
        if pred(e):
            idx = i
    return idx


def collect_after(entries, start):
    """Assistant text blocks and tool_use summaries after entries[start]."""
    texts, tools = [], []
    for e in entries[start + 1:]:
        if e.get("type") != "assistant":
            continue
        for b in e.get("message", {}).get("content", []) or []:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text":
                texts.append(b["text"])
            elif b.get("type") == "tool_use":
                tools.append(f'{b.get("name")}: {json.dumps(b.get("input", {}))[:160]}')
    return texts, tools


def review_reply(entries, mark=DEFAULT_MARK):
    """(text, tools, err) after the last user turn containing the review marker."""
    entries = main_thread(entries)
    start = last_index(entries, lambda e: e.get("type") == "user" and mark in user_text(e))
    if start is None:
        return None, [], "prompt not in transcript yet"
    texts, tools = collect_after(entries, start)
    return "\n\n".join(texts), tools, ""


def is_human_queued(e):
    """A message the user sent while the session was busy. It is stored as an attachment record, not a
    `user` record. Task notifications and other non-human queued items do not count."""
    att = e.get("attachment")
    if e.get("type") != "attachment" or not isinstance(att, dict):
        return False
    if att.get("type") != "queued_command" or att.get("commandMode") != "prompt":
        return False
    origin = att.get("origin")
    return (isinstance(origin, dict) and origin.get("kind") == "human") or att.get("humanTurn") is True


def is_new_turn(e):
    """A message that asks the session for more: a queued message, or a user record that is not only
    tool results (a typed or delivered message)."""
    if e.get("type") == "queue-operation" or is_human_queued(e):
        return True
    if e.get("type") != "user":
        return False
    c = (e.get("message") or {}).get("content")
    if isinstance(c, str):
        return bool(c.strip())
    blocks = [b for b in (c or []) if isinstance(b, dict)]
    return any(b.get("type") != "tool_result" for b in blocks)


def has_text(e):
    return e.get("type") == "assistant" and any(
        isinstance(b, dict) and b.get("type") == "text" for b in (e.get("message") or {}).get("content", []) or [])


def unanswered_after_reply(entries, start):
    """True when a new turn came in after the last assistant text that follows entries[start]: the reply
    the caller would judge is no longer the session's current state."""
    last_text = last_index(entries[start + 1:], has_text)
    if last_text is None:
        return False
    return any(is_new_turn(e) for e in entries[start + 1 + last_text + 1:])


def marker_reply(entries, mark, with_pending=False):
    """(hits, texts, tool_count) after the last user/queue-operation/attachment entry containing mark.
    With with_pending=True a 4th value says whether a newer user turn is still unanswered."""
    kinds = ("user", "queue-operation", "attachment")
    entries = main_thread(entries)
    hits = sum(1 for e in entries if e.get("type") in kinds and mark in json.dumps(e))
    start = last_index(entries, lambda e: e.get("type") in kinds and mark in json.dumps(e))
    if start is None:
        return (0, [], 0, False) if with_pending else (0, [], 0)
    texts, tools = collect_after(entries, start)
    if with_pending:
        return hits, texts, len(tools), unanswered_after_reply(entries, start)
    return hits, texts, len(tools)


def wrap_status(texts):
    """DONE when the final reply block has the line `Session Wrap done` followed only by session-wrap's own
    closing line (`You can archive this conversation now.`); HELD when that closing line says the wrap waits
    on the user (`Not ready to archive: ...`, `Next session starts fresh.`) or the block asks for a go (the reply line, in its old or its new form);
    else RUNNING. Only the last block counts, so an earlier progress line cannot trip it."""
    if not texts:
        return "RUNNING"
    last = texts[-1].rstrip()
    lines = [ln.strip() for ln in last.splitlines()]
    idx = [i for i, ln in enumerate(lines) if ln == WRAP_DONE]
    if idx:
        after = [ln for ln in lines[idx[-1] + 1:] if ln]
        if all(ln == WRAP_ARCHIVE for ln in after):
            return "DONE"
        if any(ln.startswith(WRAP_NOT_READY) or ln == WRAP_FRESH for ln in after):
            return "HELD"
    if WRAP_HELD in last or WRAP_HELD_NEW in last:
        return "HELD"
    return "RUNNING"


def parse_result_block(text):
    """Pull REVIEW RESULT from the last fenced block of the reply."""
    blocks = re.findall(r"```[^\n]*\n(.*?)```", text or "", re.S)
    out = {"review_result": None}
    if not blocks:
        return out
    for line in blocks[-1].splitlines():
        m = re.match(r"\s*REVIEW RESULT:\s*(.*)", line)
        if m:
            out["review_result"] = m.group(1).strip()
    return out


def read_session_record(path):
    """A session record as a dict with a sessionId, or None when it cannot be used."""
    try:
        with open(path) as fh:
            d = json.load(fh)
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and d.get("sessionId") and isinstance(d["sessionId"], str) else None


def scan_sessions(sessions_dir=None):
    """One read of the session records, so nothing can change between two checks. Returns
    ({sessionId: pid} for each running session, [what could not be read while it may be running]).

    A file is named <pid>.json. An unreadable one whose process runs could be any session, so a caller
    must not read "not in live" as "stopped" while the second list holds anything. A name that is not
    a pid is not a session record. A stale record whose pid was reused reads as running: that hides an
    offline session, and it can never wake a live one."""
    folder = sessions_dir or os.path.join(config_dir(), "sessions")
    try:
        names = os.listdir(folder)
    except FileNotFoundError:
        return {}, []
    except OSError:
        return {}, [folder]
    live, bad = {}, []
    for name in names:
        if not name.endswith(".json"):
            continue
        stem = name[:-len(".json")]
        name_pid = stem if stem.isdigit() else None
        path = os.path.join(folder, name)
        d = read_session_record(path)
        if d is None:
            if name_pid and pid_alive(name_pid):
                bad.append(path)
            continue
        for pid in (d.get("pid"), name_pid):
            if str(pid).isdigit() and pid_alive(pid):
                live[d["sessionId"]] = pid
                break
    return live, bad


def job_state(short):
    """The background job's state.json for an 8-character short id, or {}."""
    try:
        with open(os.path.join(config_dir(), "jobs", short, "state.json")) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def project_dir_name(cwd):
    """Claude Code's project folder name for a cwd: every character that is not a letter or a digit becomes '-'
    (the CLI's own rule, read 2026-12-02). The CLI cuts a name over 200 characters and adds a hash; such a name
    does not match here, so it is never taken as a check that passed."""
    return re.sub(r"[^a-zA-Z0-9]", "-", cwd) if cwd else None


def resolve_transcript(key, by_uuid=True, cwd=None):
    """(path, note) for the exact session's transcript. Never guesses between sessions.

    A short id is first resolved to its full uuid through the job's state.json. A short id that
    matches more than one uuid, with no job to settle it, returns (None, "AMBIGUOUS ...").
    When one uuid has files in more than one project folder, the folder of the session's cwd
    wins, else the most recently modified file (the live continuation)."""
    uuid = key
    if not by_uuid:
        st = job_state(key)
        uuid = st.get("sessionId")
        cwd = cwd or st.get("cwd")
        if not uuid:
            cands = glob.glob(os.path.join(config_dir(), "projects", "*", f"{key}*.jsonl"))
            uuids = sorted({os.path.basename(p)[:-len(".jsonl")] for p in cands})
            if len(uuids) > 1:
                return None, f"AMBIGUOUS short id {key}: {', '.join(uuids)} (pass the full uuid)"
            if not uuids:
                return None, "no transcript"
            uuid = uuids[0]
    fs = glob.glob(os.path.join(config_dir(), "projects", "*", f"{uuid}.jsonl"))
    if not fs:
        return None, "no transcript"
    want = project_dir_name(cwd)
    same = [p for p in fs if want and os.path.basename(os.path.dirname(p)) == want]
    pick = same or fs
    return max(pick, key=lambda p: os.path.getmtime(p)), None


def find_transcript(key, by_uuid=True, cwd=None):
    return resolve_transcript(key, by_uuid, cwd)[0]


def start_folder(path):
    """The folder a transcript started in: its first `cwd` record, or None. The project folder name is only the
    check (it is lossy: every other character becomes '-'): a first cwd that does not map to it gives None."""
    try:
        with open(path, errors="replace") as f:
            for line in f:
                try:
                    cwd = json.loads(line).get("cwd")
                except (ValueError, AttributeError):
                    continue
                if isinstance(cwd, str) and cwd:
                    return cwd if project_dir_name(cwd) == os.path.basename(os.path.dirname(path)) else None
    except OSError:
        return None
    return None


def session_start(sid):
    """(start, path) when the session's transcript files agree on exactly one start folder that passes the
    project folder check, else (None, None). A rename stub or a copy in another project folder fails the check,
    so it never hides the real start folder."""
    found = {}
    for p in sorted(glob.glob(os.path.join(config_dir(), "projects", "*", f"{sid}.jsonl"))):
        s = start_folder(p)
        if s:
            found.setdefault(s, p)
    return next(iter(found.items())) if len(found) == 1 else (None, None)


def holds_transcript(folder, sid):
    """True when folder's project folder holds a real transcript of sid (a title-only stub does not count)."""
    p = os.path.join(config_dir(), "projects", project_dir_name(folder), f"{sid}.jsonl")
    try:
        return os.path.isfile(p) and first_timestamp(p) is not None
    except OSError:
        return False


def trusted_start(path, cwd, start=None):
    """(start, ok) for a transcript resumed from cwd. start is the transcript's start folder when it differs from
    cwd, else None; ok is True only when that folder exists and its main checkout has a trust key. Pass start when
    the caller has already read it."""
    start = start or (start_folder(path) if path else None)
    if not start or os.path.realpath(start) == os.path.realpath(cwd):
        return None, False
    return start, os.path.isdir(start) and trust_key_set(main_checkout(start)) is True


def last_local_ts(path):
    # Deliberately reads ALL records: a sidechain timestamp still means the session was active.
    # Deliberately reads ALL records: a sidechain timestamp still means the session was active.
    last = None
    for e in read_jsonl(path):
        t = e.get("timestamp")
        if isinstance(t, str) and (last is None or t > last):
            last = t
    return last


# The CLI's --permission-mode choices. Transcripts record manual mode as "default".
CLI_MODES = ("acceptEdits", "auto", "bypassPermissions", "manual", "dontAsk", "plan")
MODE_CHOICES = ("transcript", "none", *CLI_MODES)


def transcript_permission_mode(path):
    """The last non-empty string `permissionMode` in a transcript, or None. Never raises."""
    last = None
    try:
        with open(path) as f:
            for line in f:
                try:
                    v = json.loads(line).get("permissionMode")
                except Exception:
                    continue
                if isinstance(v, str) and v:
                    last = v
    except Exception:
        return None
    return last


def cli_permission_mode(recorded):
    """Map a transcript's recorded mode to a CLI --permission-mode value, or None when unknown."""
    if recorded == "default":
        return "manual"
    return recorded if recorded in CLI_MODES else None


def wake_mode(choice, label, key, cwd):
    """The mode to pass to the wake (or None for no flag); prints one MODE line."""
    if choice == "none":
        print(f"MODE {label}: not set (--permission-mode none)")
        return None
    if choice != "transcript":
        print(f"MODE {label}: {choice} (from --permission-mode)")
        return choice
    try:
        path = find_transcript(key, cwd=cwd)
    except Exception:
        path = None
    if not path:
        print(f"MODE {label}: not set (transcript not found)")
        return None
    recorded = transcript_permission_mode(path)
    if recorded is None:
        print(f"MODE {label}: not set (no mode in the transcript)")
        return None
    mode = cli_permission_mode(recorded)
    if mode is None:
        print(f"MODE {label}: not set (recorded mode {recorded!r} not recognised)")
        return None
    print(f"MODE {label}: {mode} (from transcript)")
    return mode


def queue_flag(row):
    """(flag, gap, last local stamp) for one inventory row. A wake delivers any queued message, so
    anything that cannot be read is CHECK, never ok, and it never stops the rest of a batch."""
    try:
        f = find_transcript(row.get("local"), cwd=row.get("cwd"))
        last = last_local_ts(f) if f else None
        gap = gap_seconds(row.get("updated_at"), last)
    except (OSError, ValueError, TypeError, AttributeError):
        return "CHECK", None, None
    return gap_flag(gap), gap, last


# ---------- CLI wrappers ----------

def inv_path(work):
    return os.path.join(home(work), "inventory.json")


def load_inventory(work):
    try:
        return json.load(open(inv_path(work)))
    except OSError:
        sys.exit(f"no inventory at {inv_path(work)}; run `inventory` first")


def vm_rows(work, shorts=()):
    rows = [r for r in load_inventory(work) if r["short"]]
    return [r for r in rows if not shorts or r["short"] in shorts]


def cmd_inventory(a):
    sessions = load_pages(a.sessions)
    jobs = load_jobs(os.path.join(config_dir(), "jobs", "*", "state.json"))
    live, bad = scan_sessions()
    is_live = None if bad else live.get
    rows = build_rows(sessions, jobs, is_live)
    os.makedirs(home(a.work), exist_ok=True)
    json.dump(rows, open(inv_path(a.work), "w"), indent=1)
    for r in rows:
        print(f'{(r["short"] or "-"):8} {r["state"] or "-":8} {r["origin"][:12]:12} {r["updated"]} '
              f'| {r["title"][:60]} | {r["source"]}')
    if bad:
        print(f"WARNING {len(bad)} session record(s) cannot be read, first {bad[0]}: this machine cannot "
              "tell which sessions run, so every row with no connection_status stays UNKNOWN")
    unknown = unknown_rows(sessions, jobs, is_live)
    for s in unknown:
        print(f'UNKNOWN  {s["id"]} | {(s.get("title") or "")[:60]} | no connection_status: '
              f'save get_session for it and pass that file after the pages')
    print(f"disconnected: {len(rows)} | unknown: {len(unknown)} "
          f"| mapped to VM job: {sum(1 for r in rows if r['short'])}")
    inferred = sum(1 for r in rows if r["offline_basis"] != "reported")
    if inferred:
        print(f"of those, from the local worker check (no connection_status, VM job has no live worker): {inferred}")
    if is_live:
        running = sum(1 for s in sessions
                      if s.get("session_status") != "SESSION_STATUS_ARCHIVED" and not s.get("connection_status")
                      and worker_state_known(jobs.get(suffix(s["id"])), is_live)
                      and is_live(jobs[suffix(s["id"])]["sessionId"]))
        if running:
            print(f"left out as running on this machine (no connection_status, VM job has a live worker): {running}")
    return 3 if unknown else 0


def cmd_queue_check(a):
    for r in vm_rows(a.work, set(a.short)):
        flag, gap, last = queue_flag(r)
        print(f"{r['short']} {flag:5} remote {str(r.get('updated_at'))[:19]} local {str(last)[:19]} "
              f"gap {gap if gap is None else int(gap)}s | {r['title'][:50]}")
    return 0


def trust_hint(cwd, prompt="pickup"):
    nudge = "--nudge" if prompt == "pickup" else "--nudge --prompt review"
    print("  TRUST: the CLI saved the message. Trust the MAIN checkout key in ~/.claude.json "
          "projects[<main checkout>].hasTrustDialogAccepted (a worktree uses its main checkout's key; "
          f"cwd was {cwd}), then re-run with {nudge} (do not resend the full prompt).")


def run_pin(cfg, action, short, why):
    """Call the pin helper (`add` or `remove`). Returns (rc, output), or (None, reason) when it could not run.
    pin_cap travels as SESSION_PIN_CAP; a value already in the environment wins."""
    helper = cfg["pin_helper"]
    if not os.path.exists(helper):
        return None, f"helper not installed at {helper}; not changed"
    env = dict(os.environ)
    env.setdefault("SESSION_PIN_CAP", str(cfg["pin_cap"]))
    try:
        res = subprocess.run([sys.executable, helper, action, short, "--why", why], env=env,
                             stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as e:
        return None, f"failed ({type(e).__name__}: {e})"
    out = ((res.stdout or "") + (res.stderr or "")).strip()
    return res.returncode, out.replace("\n", " | ")[:300]


def pin_after_wake(cfg, short):
    """Pin a woken session so the daemon does not retire it again after 8 h idle. Never fails the resume."""
    rc, out = run_pin(cfg, "add", short, PIN_WHY)
    print(f"  PIN: {out}" if rc is None else f"  PIN: rc={rc} {out}")


def mem_available_kib():
    """Available memory in KiB. A Mac has no /proc/meminfo: there, vm_stat's free, speculative and
    inactive pages."""
    if sys.platform == "darwin" and MEMINFO == "/proc/meminfo":
        out = subprocess.run(["/usr/bin/vm_stat"], capture_output=True, text=True, timeout=10, check=True).stdout
        size = re.search(r"page size of (\d+) bytes", out)
        pages = dict(re.findall(r"^Pages (free|speculative|inactive):\s+(\d+)\.", out, re.M))
        if not size or len(pages) != 3:
            raise ValueError("unreadable vm_stat output")
        return sum(int(n) for n in pages.values()) * int(size[1]) // 1024
    with open(MEMINFO) as f:
        return next(int(line.split()[1]) for line in f if line.startswith("MemAvailable:"))


def load_gate():
    """Why a wake must not start now (low memory or high load), or None when the host has room.
    Fails closed: a reading that cannot be taken is a reason."""
    try:
        kib = mem_available_kib()
        load1 = os.getloadavg()[0]
        cpus = os.cpu_count()
        if not cpus:
            raise ValueError("no CPU count")
    except (OSError, ValueError, IndexError, StopIteration, subprocess.SubprocessError) as e:
        return f"cannot read memory or load ({type(e).__name__}); --ignore-load-gate overrides"
    if kib < MIN_MEM_KIB:
        return f"MemAvailable {kib / 1048576:.1f} GiB < {MIN_MEM_KIB // 1048576} GiB"
    if load1 > LOAD_PER_CPU * cpus:
        return f"load average {load1:.1f} > {LOAD_PER_CPU} x {cpus} CPUs"
    return None


def bridge_id(short):
    b = job_state(short).get("bridgeSessionId")
    return b if isinstance(b, str) else ""


def thread_url(bridge):
    return THREAD_URL + "session_" + suffix(bridge)


def link_stamp(short):
    """The job's bridge id and the mtime of its state.json (None when the file is missing)."""
    try:
        mtime = os.stat(os.path.join(config_dir(), "jobs", short, "state.json")).st_mtime_ns
    except OSError:
        mtime = None
    return bridge_id(short), mtime


def wait_for_bridge(short, before):
    """Poll the job's bridge id for up to LINK_WAIT_S. `before` is link_stamp() taken before the wake. A new
    id is returned at once. An id equal to the old one counts only when the wake rewrote state.json
    (a newer mtime): otherwise it may be the old thread's id, so the answer is "" (unknown), never a guess."""
    old_id, old_mtime = before
    for i in range(int(LINK_WAIT_S) + 1):
        seen, mtime = link_stamp(short)
        if seen and seen != old_id:
            return seen
        if i < LINK_WAIT_S:
            time.sleep(1)
    return seen if seen and mtime != old_mtime else ""


def report_link(short, row, before):
    bridge = wait_for_bridge(short, before)
    if not bridge:
        print(f"LINK {short} unknown")
        return
    new = thread_url(bridge)
    print(f"LINK {short} {new}")
    old = thread_url(row["remote"]) if row.get("remote") else None
    if old and old != new:
        print(f"MOVED {short} old={old} new={new}")


def cmd_resume(a):
    if a.allow_flagged and len(a.short) != 1:
        print("--allow-flagged takes one short id: the user clears each flagged session on its own. Nothing woken.")
        return 2
    rows = {r["short"]: r for r in vm_rows(a.work)}
    dupes = json.load(open(a.dupes)) if a.dupes else {}
    if a.dupes and a.prompt == "pickup":
        print("--dupes needs --prompt review: the pickup prompt has no dupes text. Wake the owner only, "
              "or add --prompt review. Nothing woken.")
        return 2
    mark = a.cfg["review_marker"]
    template = None
    gated = 0
    for short in a.short:
        r = rows.get(short)
        if not r or not r.get("local"):
            print(f"{short}: SKIP not in inventory (or no VM job)")
            continue
        flag, gap, _ = queue_flag(r)
        if flag != "ok":
            if not a.allow_flagged:
                if gap is None:
                    why = "no stamp to compare"
                elif gap < 0:
                    why = (f"gap {int(gap)}s, the saved inventory is older than the transcript: run inventory again; "
                           "if a wake just failed, it can stay flagged")
                else:
                    why = f"gap {int(gap)}s"
                print(f"{short}: SKIP flagged by the queue check ({why}): a message may be waiting, and a wake "
                      "runs it. Only the user can clear this; then re-run for this session alone with --allow-flagged")
                continue
        if a.nudge:
            prompt = nudge_text(mark, a.prompt)
        else:
            if template is None:
                template = open(PICKUP_TEMPLATE if a.prompt == "pickup" else TEMPLATE).read()
            prompt = fill_prompt(template, dupes.get(short), mark)
        cwd = r["cwd"] or a.cfg["default_cwd"]
        # A saved cwd that no longer exists (a removed worktree) is reported, never swapped for
        # another folder: a wake from a different cwd can load the wrong project instructions.
        if not os.path.isdir(os.path.expanduser(cwd)):
            print(f"{short}: SKIP missing cwd {cwd} (worktree removed or moved?); "
                  "rebuild the worktree from its branch (git worktree prune, then "
                  f"git worktree add {cwd} <branch>; never an empty folder) or wake this session by hand")
            continue
        # Last check before the wake: the queue check can take seconds on a long transcript, and a poller
        # can wake a session in that time. This narrows the window; it cannot close it.
        live, bad = scan_sessions()
        if r["local"] in live:
            print(f"{short}: SKIP live process, a resume would start a copy")
            continue
        if bad:
            print(f"{short}: SKIP cannot tell if it is live: {len(bad)} session record(s) cannot be read, first "
                  f"{bad[0]}. It could be this session, and a resume would start a copy. Check that process, then re-run")
            continue
        if not a.ignore_load_gate:
            why = load_gate()
            if why:
                print(f"SKIP {short} load gate: {why}")
                gated += 1
                continue
        if flag != "ok":
            print(f"{short}: WAKING a flagged session under --allow-flagged")
        before = link_stamp(short)
        mode = wake_mode(a.permission_mode, r.get("title") or short, r["local"], r.get("cwd"))
        # No flag by default: any flag can make the CLI start a copy instead of resuming (seen with other
        # flags; --permission-mode is not yet proven safe here, so `resume` passes it only when asked).
        try:
            res = subprocess.run(["claude", "--bg", *(["--permission-mode", mode] if mode else []),
                                  "--resume", r["local"], prompt], cwd=cwd,
                                 stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180)
        except (OSError, subprocess.SubprocessError) as e:
            print(f"{short}: FAIL {launch_failure(e)}; continuing")
            continue
        out = "\n".join(x for x in (res.stdout, res.stderr) if x).strip()
        print(f"{short}: rc={res.returncode} {out.replace(chr(10), ' | ')[:400]}")
        notes = cli_notes(out)  # a job name that holds these words is not a CLI notice
        if "Workspace not trusted" in notes:
            trust_hint(cwd, a.prompt)
        if "started a copy" in notes:
            m = re.search(r"started a copy[^\n]*?([0-9a-f]{8})", notes)
            print(f"  COPY: {m.group(1) if m else '(id not parsed, see output)'}; "
                  "stop it with `claude stop <id>`")
        elif res.returncode == 0 and "Workspace not trusted" not in notes and not a.no_pin:
            pin_after_wake(a.cfg, short)
        if res.returncode == 0 and "Workspace not trusted" not in notes and "started a copy" not in notes:
            report_link(short, r, before)
    return 1 if gated else 0


def cmd_read(a):
    rows = {r["short"]: r for r in vm_rows(a.work)}
    shorts = [s for s in a.short if s in rows]
    for s in a.short:
        if s not in rows:
            print(f"{s}: not in inventory")
    deadline = time.time() + a.wait
    while True:
        res = {}
        for s in shorts:
            f = find_transcript(rows[s]["local"], cwd=rows[s].get("cwd"))
            res[s] = review_reply(read_jsonl(f), a.cfg["review_marker"]) if f else (None, [], "no transcript")
        done = bool(shorts) and all(v[0] and "REVIEW RESULT:" in v[0] for v in res.values())
        if done or time.time() >= deadline:
            break
        time.sleep(POLL_S)
    for s, (text, tools, err) in res.items():
        print(f"===== {s} {rows[s]['title']}")
        if err:
            print(err)
        print(f"tool calls after prompt: {len(tools)}")
        for t in tools:
            print("  -", t)
        print("----- reply:")
        print(text or "(none yet)")
        p = parse_result_block(text)
        print(f"REVIEW RESULT: {p['review_result']}")
    return 0 if done else 1


def cmd_last_reply(a):
    for short in a.short:
        f, note = resolve_transcript(short, by_uuid=False)
        if not f:
            print(f"===== {short} {note}")
            continue
        hits, texts, tools = marker_reply(read_jsonl(f), a.mark)
        print("=====", short, "marker hits", hits)
        if hits:
            print("tool calls:", tools)
            print("\n".join(texts)[-2500:])
    return 0


def wrap_state(short, mark):
    """(status, tool count, last reply block) for one session; status also NO-TRANSCRIPT / NO-MARK."""
    f, note = resolve_transcript(short, by_uuid=False)
    if not f:
        # An ambiguous short id is never settled by guessing: it must not read as DONE or HELD.
        return ("AMBIGUOUS" if note and note.startswith("AMBIGUOUS") else "NO-TRANSCRIPT"), 0, (note or "")
    hits, texts, tools, pending = marker_reply(read_jsonl(f), mark, with_pending=True)
    if not hits:
        return "NO-MARK", 0, ""
    status = wrap_status(texts)
    # A message after the wrap (typed or queued) reopens the session until it answers again.
    if pending and status in ("DONE", "HELD"):
        status = "RUNNING"
    return status, tools, (texts[-1] if texts else "")


def cmd_wrap_wait(a):
    deadline = time.time() + a.wait
    while True:
        res = {s: wrap_state(s, a.mark) for s in a.short}
        settled = all(v[0] in ("DONE", "HELD") for v in res.values())
        if settled or time.time() >= deadline:
            break
        time.sleep(POLL_S)
    for s, (status, tools, last) in res.items():
        print(f"{s} {status} tool calls: {tools}")
        if status == "HELD":
            print("  reply tail:", last[-1200:].replace("\n", "\n    "))
    return 0 if settled else 1


def cmd_pin(a):
    action, default_why = ("add", "recovery pin") if a.cmd == "pin" else ("remove", "recovery unpin")
    bad = 0
    for short in a.short:
        rc, out = run_pin(a.cfg, action, short, a.why or default_why)
        print(f"{short}: {out}" if rc is None else f"{short}: rc={rc} {out}")
        bad += rc != 0
    return 1 if bad else 0


# ---------- resume-transcript, job-states, find-transcript (a gone environment) ----------
# A host-managed session whose environment was deleted has no VM job, so `resume` cannot wake it. These
# commands resume its transcript as a new bridged background job (session-recovery, "Host-managed sessions").

QUEUE_LOAD_PER_CPU = 2  # a queue starts the next wake only when the 1-minute load is under 2 per CPU
QUEUE_POLL_S = 20
QUEUE_WAIT_MAX_S = 1200  # give up after 20 minutes of waiting for the load
QUEUE_GAP_S = 30  # between two wakes
BRIDGE_WAIT_S = 60
SETTLED = ("blocked", "done")
FIND_WINDOW_S = 90
BACKGROUNDED = re.compile(r"backgrounded · ([0-9a-f]{6,}) · ")
BACKGROUNDED_LINE = re.compile(r"^.*backgrounded · [0-9a-f]{6,} · .*$", re.M)
APPROVAL_WORDS = {"go", "go ahead", "yes", "y", "ok", "okay", "approve", "approved", "do it", "proceed"}


def _sleep(s):
    time.sleep(s)


def global_config_path():
    """Claude Code's global settings file, which holds the per-folder trust keys. Read from the CLI
    (2026-11-29): a non-empty legacy `.config.json` in the config dir wins; else `.claude.json` in
    CLAUDE_CONFIG_DIR, or in the home folder when that is unset."""
    legacy = os.path.join(config_dir(), ".config.json")
    try:
        if os.path.isfile(legacy) and os.path.getsize(legacy) > 0:
            return legacy
    except OSError:
        pass
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return os.path.join(os.path.expanduser(env), ".claude.json") if env else os.path.expanduser("~/.claude.json")


def main_checkout(cwd):
    """The folder whose trust key Claude Code reads for cwd: a worktree's main checkout (a nested repo's own),
    else cwd itself when it is not in a git repo."""
    try:
        res = subprocess.run(["git", "-C", cwd, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                             stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
        common = res.stdout.strip() if res.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        common = ""
    if common and os.path.basename(common) == ".git":
        return os.path.dirname(common)
    return os.path.realpath(cwd)


def trust_key_set(folder):
    """True, False, or None when the settings file cannot be read."""
    try:
        with open(global_config_path()) as f:
            d = json.load(f)
    except FileNotFoundError:
        return False
    except (OSError, ValueError):
        return None
    proj = d.get("projects") if isinstance(d, dict) else None
    proj = proj if isinstance(proj, dict) else {}
    return isinstance(proj.get(folder), dict) and proj[folder].get("hasTrustDialogAccepted") is True


def _read_bytes(path):
    with open(path, "rb") as f:
        return f.read()


def _write_private(path, data):
    """Create a new file readable only by this user (whatever the umask) and write data. Refuses to replace one;
    a failed write removes the file it created."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
    except BaseException:
        os.unlink(path)
        raise
    return path


def _write_private_unique(prefix, data):
    """_write_private at the first free `<prefix>-<n>`, so two writes in the same second never collide."""
    for n in range(100):
        try:
            return _write_private(f"{prefix}-{n}", data)
        except FileExistsError:
            continue
    raise FileExistsError(f"no free name for {prefix}-<n>")


def set_trust(folder):
    """Set projects[folder].hasTrustDialogAccepted in the settings file and return the backup path. The backup
    and the temp file are private from the start; the temp file takes the original mode, and the file is read
    again right before the replace: if the CLI saved it meanwhile, the change is redone on the new copy. That
    narrows the race with a CLI write; it cannot close it (the CLI has no lock to take)."""
    p = global_config_path()
    stamp = f"{int(time.time())}-{os.getpid()}"
    backup = None
    for attempt in range(3):
        raw = _read_bytes(p)
        d = json.loads(raw)
        if not isinstance(d, dict):
            raise ValueError("the settings file is not a JSON object")
        proj = d.setdefault("projects", {})
        if not isinstance(proj, dict) or not isinstance(proj.setdefault(folder, {}), dict):
            raise ValueError("the settings file's projects entry is not a JSON object; nothing was changed")
        proj[folder]["hasTrustDialogAccepted"] = True
        if backup is None:
            backup = _write_private_unique(f"{p}.bak-trust-{stamp}", raw)
        tmp = _write_private_unique(f"{p}.tmp-trust-{stamp}-{attempt}", json.dumps(d, indent=2).encode())
        try:
            os.chmod(tmp, os.stat(p).st_mode & 0o777)
            if _read_bytes(p) != raw:
                os.unlink(tmp)
                continue
            os.replace(tmp, p)
            return backup
        except BaseException:
            if os.path.exists(tmp):
                os.unlink(tmp)
            raise
    raise OSError("the settings file kept changing during the write; nothing was changed")


def wait_new_bridge(short, wait_s=BRIDGE_WAIT_S):
    """The new job's full bridge id, read from its state.json for up to wait_s seconds, or "" (never a guess)."""
    for i in range(int(wait_s) + 1):
        b = bridge_id(short)
        if b.startswith("cse_") and len(b) > len("cse_"):
            return b
        if i < wait_s:
            _sleep(1)
    return ""


def cli_notes(out):
    """The CLI output without its `backgrounded · <short> · <name>` line, so a session title that holds words
    such as "already running" never reads as a CLI notice."""
    return BACKGROUNDED_LINE.sub("", out)


def launch_failure(e):
    """A one-line reason for a launch that raised. Never the command line: a timeout's text holds the wake text."""
    if isinstance(e, subprocess.TimeoutExpired):
        return (f"the CLI did not answer within {int(e.timeout)} s; launch status unknown: "
                "run `recovery.py job-states` and look for a new job before you retry")
    return f"could not run the resume ({type(e).__name__}: {getattr(e, 'strerror', None) or 'no detail'})"


APPROVAL_WRAPPERS = "`'\"“”‘’*_~.!,;:()[] \t\r\n﻿"


def is_only_approval(text):
    """True when the whole wake text is an approval word, under any quotes, Markdown marks, end punctuation,
    a byte-order mark or extra spaces (`"go".`, `**Go**`, `go  ahead`)."""
    flat = " ".join(text.split())  # every Unicode space (a no-break space too) becomes one plain space first
    return " ".join(flat.strip(APPROVAL_WRAPPERS).lower().split()) in APPROVAL_WORDS


def resume_one(a, cwd, title, sid, prompt):
    """Resume one transcript. Returns (ok, pin_ok); prints one REFUSE or FAIL line on a refusal."""
    print(f"NOTE queue check: the caller must have cleared the queue check for {title} (session-recovery, step 2); "
          "this command does not run it and never sends a go")
    if is_only_approval(prompt):
        print(f"REFUSE {title}: the wake text is only an approval word ({prompt.strip()[:20]!r}); never wake a "
              "session with a go (hard rule 2)")
        return False, True
    if not a.ignore_load_gate:
        why = load_gate()
        if why:
            print(f"REFUSE {title}: load gate: {why}")
            return False, True
    if not os.path.isdir(cwd):
        print(f"REFUSE {title}: missing cwd {cwd}; rebuild the worktree from its branch in its main checkout "
              "(git worktree prune, then git worktree add <path> <branch>; never an empty folder)")
        return False, True
    main = main_checkout(cwd)
    # A session that moved from its start folder into a worktree of a nested repo keeps its transcript under the
    # start folder's project folder. When the given cwd is not trusted, or its project folder does not hold the
    # transcript, a trusted start folder is the resume folder, and no trust key changes.
    start, path = session_start(sid)
    start, start_ok = trusted_start(path, cwd, start)
    if start_ok:
        why = (f"main checkout {main} has no trust key" if trust_key_set(main) is False else
               "its project folder does not hold the transcript" if not holds_transcript(cwd, sid) else None)
        if why:
            print(f"FROM-START {title}: resuming from the transcript's start folder {start}, not {cwd} ({why}); "
                  "no trust key changed")
            cwd, main = start, main_checkout(start)
        start = None  # a trusted start folder never explains a trust refusal
    if a.fix_trust and trust_key_set(main) is False:
        try:
            backup = set_trust(main)
        except (OSError, ValueError) as e:
            print(f"REFUSE {title}: --fix-trust could not write {global_config_path()} ({type(e).__name__}: {e})")
            return False, True
        print(f"TRUST set for {main} in {global_config_path()} (backup {backup})")
    # The live check is the last read before the wake (as in `resume`): it narrows the window, it cannot close it.
    live, bad = scan_sessions()
    if sid in live:
        print(f"REFUSE {title}: live process {live[sid]} holds {sid}; a resume would start a copy (hard rule 3)")
        return False, True
    if bad:
        print(f"REFUSE {title}: cannot tell if {sid} is live: {len(bad)} session record(s) cannot be read, "
              f"first {bad[0]}; check that process, then re-run")
        return False, True
    mode = wake_mode(a.permission_mode, title, sid, cwd)
    try:
        res = subprocess.run(["claude", "--bg", "--remote-control", "--name", title,
                              *(["--permission-mode", mode] if mode else []), "--resume", sid, prompt],
                             cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"FAIL {title}: {launch_failure(e)}")
        return False, True
    out = "\n".join(x for x in (res.stdout, res.stderr) if x).strip()
    print(f"RESUME {title} rc={res.returncode} {out.replace(chr(10), ' | ')[:400]}")
    m = BACKGROUNDED.search(out)
    short = m.group(1) if m else None
    notes = cli_notes(out)
    if "Workspace not trusted" in notes:
        also = ""
        if start:
            also = (f"; the transcript's start folder {start} "
                    + ("is not trusted either" if os.path.isdir(start) else "does not exist"))
        print(f"REFUSE {title}: Workspace not trusted: main checkout {main} has no trust key "
              f"(projects[\"{main}\"].hasTrustDialogAccepted in {global_config_path()}){also}; "
              "re-run with --fix-trust to set it")
        return False, True
    if "started a copy" in notes or "already running" in notes:
        copy = re.search(r"started a copy[^\n]*?([0-9a-f]{8})", notes)
        stop = short or (copy.group(1) if copy else None)
        cmd = f"`claude stop {stop}`" if stop else "`claude stop <new id>` (id not parsed, see the RESUME line)"
        print(f"REFUSE {title}: a live process held the session and the CLI started a copy: stop it with {cmd}; "
              "do not relaunch in this run")
        return False, True
    if res.returncode != 0:
        print(f"FAIL {title}: rc={res.returncode}")
        return False, True
    if not short:
        print(f"FAIL {title}: no `backgrounded · <short> · <title>` line in the CLI output")
        return False, True
    bridge = wait_new_bridge(short)  # also waits for the job's state.json, which the pin helper needs
    rc, pout = run_pin(a.cfg, "add", short, PIN_WHY)
    print(f"PIN {short} {pout}" if rc is None else f"PIN {short} rc={rc} {pout}")
    print(f"LINK {short} {thread_url(bridge)}" if bridge else f"LINK {short} unknown")
    return True, rc == 0


DELEGATE_PIN_WHY = "delegate"
EFFORTS = ("low", "medium", "high", "xhigh", "max")


def start_one(a, cwd, title, brief):
    """Start one NEW bridged background session from a brief. Returns 0 (started and pinned), else 1.
    Prints one REFUSE or FAIL line when nothing started, and a DELEGATED line once a job exists."""
    if not brief.strip() or is_only_approval(brief):
        print(f"REFUSE {title}: the brief is empty or only an approval word; a brief states the task, "
              "and a go is never the whole message")
        return 1
    if not a.ignore_load_gate:
        why = load_gate()
        if why:
            print(f"REFUSE {title}: load gate: {why}")
            return 1
    if not os.path.isdir(cwd):
        print(f"REFUSE {title}: missing cwd {cwd}")
        return 1
    main = main_checkout(cwd)
    if a.fix_trust and trust_key_set(main) is False:
        try:
            backup = set_trust(main)
        except (OSError, ValueError) as e:
            print(f"REFUSE {title}: --fix-trust could not write {global_config_path()} ({type(e).__name__}: {e})")
            return 1
        print(f"TRUST set for {main} in {global_config_path()} (backup {backup})")
    flags = []
    for flag, value in (("--model", a.model), ("--effort", a.effort), ("--permission-mode", a.permission_mode)):
        if value:
            flags += [flag, value]
    try:
        res = subprocess.run(["claude", "--bg", "--remote-control", "--name", title, *flags, brief],
                             cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"FAIL {title}: {launch_failure(e)}")
        return 1
    out = "\n".join(x for x in (res.stdout, res.stderr) if x).strip()
    m = BACKGROUNDED.search(out)
    short = m.group(1) if m else None
    # Never print CLI output: an error can echo any part of the brief. Show the status, and on a failure only
    # how many lines were withheld.
    print(f"START {title} rc={res.returncode} short={short or 'none'}")
    notes = cli_notes(out)
    if res.returncode != 0 or not short:
        lines = sum(1 for x in notes.splitlines() if x.strip())
        print(f"CLI output withheld ({lines} line(s)): it can quote the brief; to see it, run the same "
              "claude command by hand with a one-line test prompt")
    if "Workspace not trusted" in notes:
        print(f"REFUSE {title}: Workspace not trusted: main checkout {main} has no trust key "
              f"(projects[\"{main}\"].hasTrustDialogAccepted in {global_config_path()}); "
              "re-run with --fix-trust to set it")
        return 1
    if res.returncode != 0:
        print(f"FAIL {title}: rc={res.returncode}")
        return 1
    if not short:
        print(f"FAIL {title}: no `backgrounded · <short> · <title>` line in the CLI output; a job may still "
              "have started: run `recovery.py job-states` and look for it before you retry")
        return 1
    bridge = wait_new_bridge(short)  # also waits for the job's state.json, which the pin helper needs
    link = thread_url(bridge) if bridge else "unknown"
    print(f"LINK {short} {link}")
    sid = job_state(short).get("sessionId")
    print(f"SESSION {short} {sid if isinstance(sid, str) and sid else 'unknown'}")
    rc, pout = run_pin(a.cfg, "add", short, DELEGATE_PIN_WHY)
    print(f"PIN {short} {pout}" if rc is None else f"PIN {short} rc={rc} {pout}")
    pin_ok = rc == 0
    print(f"DELEGATED {short} | {title} | {link}")
    if not pin_ok:
        print(f"NOTE the session started but is not pinned: do not run start again (it would start a second "
              f"session); pin it with `recovery.py pin {short}` or it closes after 8 h idle")
        return 1
    return 0


def cmd_start(a):
    try:
        with open(a.brief_file, encoding="utf-8") as f:
            brief = f.read()
    except (OSError, UnicodeError) as e:
        print(f"REFUSE {a.title}: cannot read the brief file ({type(e).__name__}: {e})")
        return 1
    return start_one(a, os.path.abspath(os.path.expanduser(a.cwd)), a.title, brief)


def read_prompt(path, mark):
    if path:
        with open(path, encoding="utf-8") as f:
            return f.read()
    with open(PICKUP_TEMPLATE) as f:
        return fill_prompt(f.read(), None, mark)


def wait_for_queue_load(title):
    """True when the 1-minute load is under QUEUE_LOAD_PER_CPU per CPU, waiting up to QUEUE_WAIT_MAX_S."""
    waited = 0
    while True:
        try:
            load1, cpus = os.getloadavg()[0], os.cpu_count() or 1
        except OSError:
            return True  # the per-wake load gate fails closed on an unreadable load
        if load1 < QUEUE_LOAD_PER_CPU * cpus:
            return True
        if waited >= QUEUE_WAIT_MAX_S:
            print(f"GAVE UP waiting for load before: {title} (load {load1:.1f} on {cpus} CPUs "
                  f"after {waited // 60} min)")
            return False
        print(f"WAIT load {load1:.1f} >= {QUEUE_LOAD_PER_CPU} x {cpus} CPUs before: {title}")
        _sleep(QUEUE_POLL_S)
        waited += QUEUE_POLL_S


def queue_rows(path):
    rows = []
    with open(path) as f:
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if not parts[0].strip() or parts[0].lstrip().startswith("#"):
                continue
            if len(parts) < 3 or not parts[2].strip():
                rows.append((None, line.strip()))
                continue
            rows.append(((parts[0], parts[1], parts[2].strip(), parts[3].strip() if len(parts) > 3 else ""), None))
    return rows


def cmd_resume_transcript(a):
    single = (a.cwd, a.title, a.session_id)
    if a.queue and any(single):
        print("--queue takes no --cwd, --title or --session-id: put each session on its own queue line")
        return 2
    if not a.queue and not all(single):
        print("give --cwd, --title and --session-id, or --queue <file>")
        return 2
    mark = a.cfg["review_marker"]
    if not a.queue:
        try:
            prompt = read_prompt(a.prompt_file, mark)
        except (OSError, UnicodeError) as e:
            print(f"REFUSE {a.title}: cannot read the prompt file ({type(e).__name__}: {e})")
            return 1
        ok, pin_ok = resume_one(a, os.path.expanduser(a.cwd), a.title, a.session_id, prompt)
        return 0 if ok and pin_ok else 1
    resumed = failed = pin_bad = 0
    rows = queue_rows(a.queue)
    for i, (row, bad_line) in enumerate(rows):
        if bad_line is not None:
            print(f"REFUSE queue line: need cwd<TAB>title<TAB>session id[<TAB>prompt file]: {bad_line[:120]}")
            failed += 1
            continue
        cwd, title, sid, pfile = row
        if not a.ignore_load_gate and not wait_for_queue_load(title):
            print(f"QUEUE STOPPED {resumed} resumed, {failed} refused or failed, {len(rows) - i} not started")
            return 3
        print(f"--- {dt.datetime.now(dt.timezone.utc):%H:%M:%S}Z {title}")
        try:
            prompt = read_prompt(pfile or a.prompt_file, mark)
        except (OSError, UnicodeError) as e:
            print(f"REFUSE {title}: cannot read the prompt file ({type(e).__name__}: {e})")
            failed += 1
            continue
        ok, pin_ok = resume_one(a, os.path.expanduser(cwd), title, sid, prompt)
        resumed += ok
        failed += not ok
        pin_bad += not pin_ok
        if ok and i < len(rows) - 1:
            _sleep(QUEUE_GAP_S)
    print(f"QUEUE DONE {resumed} resumed, {failed} refused or failed, {pin_bad} pin(s) refused")
    return 0 if not failed and not pin_bad else 1


def job_line(short):
    """(line, state) for one job: short | name | state | detail | thread link."""
    try:
        with open(os.path.join(config_dir(), "jobs", short, "state.json")) as f:
            d = json.load(f)
        if not isinstance(d, dict):
            raise ValueError("not an object")
    except (OSError, ValueError) as e:
        return f"{short} | ERR {type(e).__name__}", None
    b = d.get("bridgeSessionId") if isinstance(d.get("bridgeSessionId"), str) else ""
    link = thread_url(b) if b.startswith("cse_") and len(b) > 4 else "no-thread"
    detail = " ".join(str(d.get("detail") or "").split())[:80]
    return f"{short} | {d.get('name') or ''} | {d.get('state') or ''} | {detail} | {link}", d.get("state")


def all_job_shorts():
    return sorted(os.path.basename(os.path.dirname(p))
                  for p in glob.glob(os.path.join(config_dir(), "jobs", "*", "state.json")))


def cmd_job_states(a):
    def read():
        return [job_line(s) for s in (a.short or all_job_shorts())]
    rows = read()
    if a.wait_settled:
        base = sum(st in SETTLED for _, st in rows)
        waited = 0
        while sum(st in SETTLED for _, st in rows) < base + a.wait_settled and waited < a.timeout:
            step = min(QUEUE_POLL_S, a.timeout - waited)
            _sleep(step)
            waited += step
            rows = read()
        reached = sum(st in SETTLED for _, st in rows) >= base + a.wait_settled
    for line, _ in rows:
        print(line)
    if a.wait_settled:
        print(f"SETTLED {sum(st in SETTLED for _, st in rows)} (was {base}, wanted {a.wait_settled} more): "
              + ("reached" if reached else "timed out"))
        return 0 if reached else 1
    return 0


def transcript_files():
    """Top-level transcripts in the account's projects folders; sub-agent files (<uuid>/subagents/, agent-*)
    are skipped."""
    return sorted(p for p in glob.glob(os.path.join(config_dir(), "projects", "*", "*.jsonl"))
                  if not os.path.basename(p).startswith("agent-"))


def first_timestamp(path):
    with open(path, errors="replace") as f:
        for line in f:
            try:
                t = json.loads(line).get("timestamp")
            except (ValueError, AttributeError):
                continue
            if isinstance(t, str):
                return t
    return None


def has_title(path, title):
    with open(path, errors="replace") as f:
        for line in f:
            if '"customTitle"' not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict) and e.get("customTitle") == title:
                return True
    return False


def summary(path):
    first = last = cwd = None
    with open(path, errors="replace") as f:
        for line in f:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict):
                continue
            t = e.get("timestamp")
            if isinstance(t, str):
                first = t if first is None or t < first else first
                last = t if last is None or t > last else last
            if isinstance(e.get("cwd"), str):
                cwd = e["cwd"]
    return first, last, cwd, os.path.getsize(path)


def cmd_find_transcript(a):
    if not (a.session_id or a.created_at or a.title):
        print("give --session-id, --created-at or --title")
        return 2
    want = None
    if a.created_at:
        try:
            want = parse_ts(a.created_at)
        except ValueError:
            print(f"--created-at {a.created_at!r} is not an ISO time (for example 2026-11-27T09:05:00Z)")
            return 2
        if want.tzinfo is None:
            want = want.replace(tzinfo=dt.timezone.utc)  # claude.ai created_at is UTC
    # A file with no timestamped record (a rename's title-only stub) is not a transcript to resume.
    files = [p for p in transcript_files() if first_timestamp(p)]
    kind, found = None, []
    if a.session_id:
        kind, found = "id", [p for p in files if os.path.basename(p) == f"{a.session_id}.jsonl"]
    if not found and a.title:
        kind, found = "title", [p for p in files if has_title(p, a.title)]
    if not found and want is not None:
        found = []
        for p in files:
            t = first_timestamp(p)
            try:
                if t and abs((parse_ts(t) - want).total_seconds()) <= FIND_WINDOW_S:
                    found.append(p)
            except (ValueError, TypeError):
                continue
        kind = "time"
    for p in found:
        first, last, cwd, size = summary(p)
        start = start_folder(p)
        _, start_ok = trusted_start(p, cwd, start) if cwd and start else (None, False)
        print(f"CANDIDATE {kind} {p} first={first} last={last} cwd={cwd} size={size} "
              f"start={start or 'unknown'} resume_from={start if start_ok else cwd}")
    if len(found) == 1:
        return 0
    if not found:
        print("NO MATCH: no transcript by id, title or start time; stop and ask the user")
    else:
        print(f"SEVERAL ({len(found)}) by {kind}: never a pick; compare the cwd and last entry with the thread, "
              "or stop and ask the user")
    return 3


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--work", default=None, help="state dir (default: work_dir from config)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("inventory", help="list disconnected sessions and join VM jobs; "
                                         "exit 3 if a session that is not archived has no connection_status and this machine cannot decide it")
    s.add_argument("--sessions", nargs="+", required=True, metavar="FILE",
                   help="session list pages, then any saved get_session results "
                        "(raw MCP result text or bare ccr JSON)")
    s.set_defaults(fn=cmd_inventory)

    s = sub.add_parser("queue-check", help="flag sessions whose remote update does not fit the idle-retirement gap")
    s.add_argument("short", nargs="*", help="short ids (default: all)")
    s.set_defaults(fn=cmd_queue_check)

    s = sub.add_parser("resume", help="resume offline VM sessions with the pickup (default) or review prompt")
    s.add_argument("short", nargs="+")
    s.add_argument("--dupes", metavar="FILE", help="JSON map short -> duplicate-group text")
    s.add_argument("--nudge", action="store_true", help="send the short follow-up instead of the full prompt")
    s.add_argument("--prompt", choices=["review", "pickup"], default="pickup",
                   help="wake prompt: pickup (default: re-check, then plan or wrap; NOT read-only) or review (read-only)")
    s.add_argument("--no-pin", action="store_true", help="do not pin the sessions that wake")
    s.add_argument("--permission-mode", choices=MODE_CHOICES, default="none",
                   help="mode for the woken job: none (default: no flag, the job keeps its own), transcript "
                        "(the session's last recorded mode), or a CLI mode")
    s.add_argument("--ignore-load-gate", action="store_true",
                   help="wake even when MemAvailable < 2 GiB, the 1-minute load is over 3 x CPUs, or either cannot be read")
    s.add_argument("--allow-flagged", action="store_true",
                   help="wake ONE session the queue check flagged, only after the user has cleared it")
    s.set_defaults(fn=cmd_resume)

    s = sub.add_parser("read", help="print each session's reply to the review prompt")
    s.add_argument("--wait", type=int, default=0, metavar="SECONDS", help="poll every 30 s up to this long")
    s.add_argument("short", nargs="+")
    s.set_defaults(fn=cmd_read)

    s = sub.add_parser("last-reply", help="print assistant text after the last entry containing MARK")
    s.add_argument("mark")
    s.add_argument("short", nargs="+")
    s.set_defaults(fn=cmd_last_reply)

    s = sub.add_parser("wrap-wait", help="wait for each session's wrap reply: DONE, HELD, or still RUNNING")
    s.add_argument("--mark", required=True, help="text in the message that asked for the wrap")
    s.add_argument("--wait", type=int, default=0, metavar="SECONDS", help="poll every 30 s up to this long")
    s.add_argument("short", nargs="+")
    s.set_defaults(fn=cmd_wrap_wait)

    for name, text in (("pin", "pin sessions so the daemon does not idle-retire them"),
                       ("unpin", "release session pins")):
        s = sub.add_parser(name, help=text)
        s.add_argument("--why", default="", help="reason recorded in the pin log")
        s.add_argument("short", nargs="+")
        s.set_defaults(fn=cmd_pin)

    s = sub.add_parser("resume-transcript",
                       help="resume a host-managed session whose environment is gone, from its transcript, as a "
                            "new bridged background job (one, or a --queue file one at a time); pins it, prints its link")
    s.add_argument("--cwd", help="find-transcript's resume_from folder (a trusted start folder wins when --cwd is "
                                     "untrusted or its project folder lacks the transcript)")
    s.add_argument("--title", help="the session's title (the new job's name)")
    s.add_argument("--session-id", help="the local session id (the transcript's file name without .jsonl)")
    s.add_argument("--prompt-file", help="wake text (default: the filled pickup prompt); never a go")
    s.add_argument("--permission-mode", choices=MODE_CHOICES, default="transcript",
                   help="mode for the woken job: transcript (default: the session's last recorded mode), "
                        "none (no flag), or a CLI mode")
    s.add_argument("--queue", metavar="TSV", help="lines of cwd<TAB>title<TAB>session id[<TAB>prompt file]")
    s.add_argument("--ignore-load-gate", action="store_true",
                   help="wake even when MemAvailable < 2 GiB, the 1-minute load is over 3 x CPUs, or either cannot "
                        "be read; a queue also stops waiting for the load")
    s.add_argument("--fix-trust", action="store_true",
                   help="set the main checkout's hasTrustDialogAccepted in the settings file (backup, atomic replace)")
    s.set_defaults(fn=cmd_resume_transcript)

    s = sub.add_parser("start", help="start a NEW named, bridged background session from a brief file; "
                                      "pins it, prints its link")
    s.add_argument("--cwd", required=True, help="a trusted folder: a repo's main checkout or a worktree")
    s.add_argument("--title", required=True, help="the name claude.ai shows")
    s.add_argument("--brief-file", required=True, help="the brief; its text is the first message")
    s.add_argument("--model", help="for example opus, sonnet, haiku (default: the account default)")
    s.add_argument("--effort", choices=EFFORTS)
    s.add_argument("--permission-mode", choices=CLI_MODES,
                   help="default: no flag, so the account's settings decide")
    s.add_argument("--ignore-load-gate", action="store_true",
                   help="start even when MemAvailable < 2 GiB, the 1-minute load is over 3 x CPUs, or either cannot be read")
    s.add_argument("--fix-trust", action="store_true",
                   help="set the main checkout's hasTrustDialogAccepted in the settings file (backup, atomic replace)")
    s.set_defaults(fn=cmd_start)

    s = sub.add_parser("job-states", help="one line per background job: short | name | state | detail | link")
    s.add_argument("short", nargs="*", help="short ids (default: all jobs)")
    s.add_argument("--wait-settled", type=int, default=0, metavar="N",
                   help="poll every 20 s; exit 0 when N more jobs read blocked or done, 1 at --timeout")
    s.add_argument("--timeout", type=int, default=900, metavar="SECONDS")
    s.set_defaults(fn=cmd_job_states)

    s = sub.add_parser("find-transcript", help="find a transcript by id, else custom title, else start time "
                                               "(within 90 s); exit 3 on zero or several candidates")
    s.add_argument("--session-id")
    s.add_argument("--created-at", metavar="ISO", help="the session's created_at")
    s.add_argument("--title")
    s.set_defaults(fn=cmd_find_transcript)

    a = p.parse_args(argv)
    a.cfg = load_config()
    a.work = a.work or a.cfg["work_dir"]
    return a.fn(a)


if __name__ == "__main__":
    sys.exit(main())
