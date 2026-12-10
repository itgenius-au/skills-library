#!/usr/bin/env python3
"""trigger-audit.py - read-only check of whether a skill ran after prompts that should trigger it.

Finds human prompts matching your wording families, then reports whether the target skill was
called in the same session within a window. Reads the vault with two SELECTs per vault; the
wording regexes are applied here in Python and never go into SQL.

Examples:
  trigger-audit.py --skill my-skill --family "status=where are we|what.?s left"
  trigger-audit.py --skill my-skill --family "a=foo|bar" --vault your-project.your_dataset --json out.json
"""
import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys

DEFAULT_DATASET = "claude_memory_vault"

# Automated or pasted prompts that carry no human wording. Checked on the first 120 chars.
AUTO_PATTERNS = [
    r"^your response above was cut off",
    r"^<",
    r"^\[",
    r"^caveat:",
    r"^base directory",
    r"pickup prompt",
    r"resume prompt",
    r"^\(re-invocation of /",
]
_AUTO_RE = [re.compile(p, re.IGNORECASE) for p in AUTO_PATTERNS]

ID_RE = re.compile(r"^[a-z0-9_.-]+$")
SKILL_RE = re.compile(r"^[A-Za-z0-9:_-]+$")


# ---------- pure logic ----------

def parse_ts(x):
    """bq json timestamp (epoch-seconds string/float, or ISO with optional ' UTC'/'Z') -> naive UTC."""
    epoch = dt.datetime(1970, 1, 1)
    if isinstance(x, (int, float)):
        return epoch + dt.timedelta(seconds=float(x))
    s = str(x).strip()
    try:
        return epoch + dt.timedelta(seconds=float(s))
    except ValueError:
        pass
    s = re.sub(r"\s*UTC$", "", s)
    s = re.sub(r"Z$", "", s)
    s = s.replace("T", " ")
    s = re.sub(r"[+-]00:?00$", "", s)
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(s, fmt)
        except ValueError:
            continue
    raise ValueError("unparseable timestamp: %r" % (x,))


def is_automated(text):
    head = text[:120]
    return any(r.search(head) for r in _AUTO_RE)


def classify(text, families):
    """families: list of (label, compiled regex). Returns the labels the text matches."""
    return [label for label, rx in families if rx.search(text)]


def audit(prompts, skill_calls, skill, families, window_min=10, max_len=400):
    """prompts: dicts with vault, session_id, ts (datetime), text.
    skill_calls: dicts with vault, session_id, ts (datetime), skill.
    Returns one row dict per kept prompt."""
    window = dt.timedelta(minutes=window_min)
    by_session = {}
    for c in skill_calls:
        if c.get("skill"):
            by_session.setdefault((c["vault"], c["session_id"]), []).append(c)
    rows = []
    for p in prompts:
        text = (p.get("text") or "").strip()
        if not text or len(text) > max_len or is_automated(text):
            continue
        fams = classify(text, families)
        if not fams:
            continue
        start, end = p["ts"], p["ts"] + window
        hit = False
        others = []
        for c in sorted(by_session.get((p["vault"], p["session_id"]), []), key=lambda c: c["ts"]):
            if not (start <= c["ts"] <= end):
                continue
            if skill in c["skill"]:
                hit = True
            elif c["skill"] not in others:
                others.append(c["skill"])
        rows.append({
            "vault": p["vault"], "ts": p["ts"], "session_id": p["session_id"],
            "families": fams, "hit": hit, "other_skills": others[:3], "text": text,
        })
    return rows


def summarize(rows):
    """Counts per family and per vault. A multi-family prompt counts once in each family."""
    fam, vault = {}, {}
    for r in rows:
        for f in r["families"]:
            d = fam.setdefault(f, {"asks": 0, "hits": 0})
            d["asks"] += 1
            d["hits"] += 1 if r["hit"] else 0
        v = vault.setdefault(r["vault"], {"asks": 0, "hits": 0})
        v["asks"] += 1
        v["hits"] += 1 if r["hit"] else 0
    return {"families": fam, "vaults": vault}


# ---------- validation ----------

def valid_id(value):
    if not ID_RE.fullmatch(value):
        raise argparse.ArgumentTypeError("invalid project/dataset id: %r" % value)
    return value


def valid_skill(value):
    if not SKILL_RE.fullmatch(value):
        raise argparse.ArgumentTypeError("invalid skill name: %r" % value)
    return value


def valid_date(value):
    try:
        return dt.datetime.strptime(value, "%Y-%m-%d")
    except ValueError:
        raise argparse.ArgumentTypeError("not a YYYY-MM-DD date: %r" % value)


def parse_vault(value):
    # The first dot splits project from dataset.
    project, _, dataset = value.partition(".")
    dataset = dataset or DEFAULT_DATASET
    valid_id(project)
    valid_id(dataset)
    return project, dataset


def parse_family(value):
    label, sep, pattern = value.partition("=")
    if not sep or not label or not pattern:
        raise argparse.ArgumentTypeError("--family needs LABEL=REGEX, got %r" % value)
    try:
        return label, re.compile(pattern, re.IGNORECASE)
    except re.error as e:
        raise argparse.ArgumentTypeError("bad regex in family %r: %s" % (label, e))


# ---------- bq ----------

def _ts_lit(d):
    return "TIMESTAMP('%s')" % d.strftime("%Y-%m-%d %H:%M:%S")


def calls_sql(project, dataset, since):
    where_since = ""
    if since is not None:
        where_since = " AND timestamp >= %s" % _ts_lit(since - dt.timedelta(days=1))
    return (
        "SELECT session_id, timestamp, REGEXP_EXTRACT(tool_calls, r'\"skill\":\\s*\"([^\"]+)\"') AS skill "
        "FROM `%s.%s.messages` WHERE role='assistant' AND NOT IFNULL(is_sidechain,FALSE) "
        "AND STRPOS(IFNULL(tool_calls,''),'\"Skill\"')>0%s "
        "QUALIFY ROW_NUMBER() OVER (PARTITION BY uuid ORDER BY timestamp)=1"
    ) % (project, dataset, where_since)


def prompts_sql(project, dataset, since, until):
    where_until = " AND timestamp < %s" % _ts_lit(until) if until is not None else ""
    return (
        "SELECT session_id, uuid, timestamp, "
        "REGEXP_REPLACE(content, r'(?s)<system-reminder>.*?</system-reminder>', '') AS text "
        "FROM `%s.%s.messages` WHERE role='user' AND NOT IFNULL(is_sidechain,FALSE) "
        "AND content IS NOT NULL AND timestamp >= %s%s "
        "AND STRPOS(content,'Base directory for this skill')=0 "
        "AND STRPOS(content,'<task-notification>')=0 "
        "AND STRPOS(content,'tool_use_id')=0 "
        "AND STRPOS(content,'<command-name>')=0 "
        "AND STRPOS(content,'This session is being continued')=0 "
        "QUALIFY ROW_NUMBER() OVER (PARTITION BY uuid ORDER BY timestamp)=1"
    ) % (project, dataset, _ts_lit(since), where_until)


def find_vault_py():
    here = os.path.dirname(os.path.abspath(__file__))
    for p in (os.path.join(here, "_vault.py"),
              os.path.join(here, "..", "..", "session-vault-setup", "scripts", "_vault.py")):
        if os.path.isfile(p):
            return p
    return None


def default_vault():
    """Own vault from _vault.py. Returns (project, dataset, gcloud_config_dir)."""
    vp = find_vault_py()
    if not vp:
        sys.exit("trigger-audit: _vault.py not found (looked beside this script and in "
                 "../../session-vault-setup/scripts/)")
    out = subprocess.run([sys.executable, vp, "--shell-env"], capture_output=True, text=True).stdout
    env = {}
    for line in out.splitlines():
        m = re.match(r"^(?:export\s+)?(VAULT_[A-Z_]+)=(.*)$", line.strip())
        if m:
            v = m.group(2).strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "'\"":
                v = v[1:-1]
            env[m.group(1)] = v
    if not env.get("VAULT_BQ_PROJECT"):
        sys.exit("trigger-audit: no BigQuery project resolved (set logging.bq_project or "
                 "gcp.personal_project), or pass --vault.")
    return (env["VAULT_BQ_PROJECT"], env.get("VAULT_BQ_DATASET") or DEFAULT_DATASET,
            env.get("VAULT_GCLOUD_CONFIG"))


def run_bq(sql, project, gcloud_config):
    env = dict(os.environ)
    # Only the default (own) vault uses the isolated vault SA config; --vault keeps the caller's
    # ambient credentials so access to other vaults (and impersonation env vars) work.
    if gcloud_config:
        env["CLOUDSDK_CONFIG"] = gcloud_config
    cmd = ["bq", "query", "--project_id=" + project, "--nouse_legacy_sql",
           "--format=json", "--max_rows=100000", sql]
    r = subprocess.run(cmd, capture_output=True, text=True, env=env)
    if r.returncode != 0:
        raise RuntimeError(r.stderr[-300:])
    return json.loads(r.stdout or "[]")


# ---------- main ----------

def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Report whether a skill ran after prompts that should trigger it (read-only).")
    ap.add_argument("--skill", required=True, type=valid_skill,
                    help="substring of the Skill call name, e.g. my-skill")
    ap.add_argument("--family", action="append", required=True, type=parse_family, metavar="LABEL=REGEX",
                    help="case-insensitive wording regex; repeatable")
    ap.add_argument("--since", type=valid_date, help="YYYY-MM-DD; default: first run of the skill")
    ap.add_argument("--until", type=valid_date, help="YYYY-MM-DD (exclusive)")
    ap.add_argument("--window-min", type=int, default=10)
    ap.add_argument("--max-len", type=int, default=400)
    ap.add_argument("--vault", action="append", type=parse_vault, metavar="PROJECT[.DATASET]",
                    help="repeatable, e.g. your-project.your_dataset; uses your ambient gcloud "
                         "credentials. Default: your own vault")
    ap.add_argument("--json", dest="json_path", metavar="PATH", help="write all classified rows as JSON")
    ap.add_argument("--show", choices=("hits", "misses", "all"), default="misses")
    a = ap.parse_args(argv)

    if a.vault:
        vaults = [(p, d, None) for p, d in a.vault]
    else:
        vaults = [default_vault()]

    failed = False
    calls, ok_vaults = [], []
    for p, d, cfg in vaults:
        label = "%s.%s" % (p, d)
        try:
            for r in run_bq(calls_sql(p, d, a.since), p, cfg):
                if r.get("skill") and r.get("timestamp") is not None:
                    calls.append({"vault": label, "session_id": r["session_id"],
                                  "ts": parse_ts(r["timestamp"]), "skill": r["skill"]})
            ok_vaults.append((p, d, cfg))
        except Exception as e:
            failed = True
            print("trigger-audit: vault %s failed: %s" % (label, e), file=sys.stderr)

    since = a.since
    if since is None:
        runs = [c["ts"] for c in calls if a.skill in c["skill"]]
        if not runs:
            print("trigger-audit: skill %r never ran in the vaults queried; pass --since." % a.skill,
                  file=sys.stderr)
            return 2
        since = min(runs)
        print("Default --since = first run of %s: %s UTC" % (a.skill, since.strftime("%Y-%m-%d %H:%M:%S")))

    prompts = []
    for p, d, cfg in ok_vaults:
        label = "%s.%s" % (p, d)
        try:
            for r in run_bq(prompts_sql(p, d, since, a.until), p, cfg):
                if r.get("timestamp") is None:
                    continue
                prompts.append({"vault": label, "session_id": r["session_id"],
                                "ts": parse_ts(r["timestamp"]), "text": r.get("text") or ""})
        except Exception as e:
            failed = True
            print("trigger-audit: vault %s failed: %s" % (label, e), file=sys.stderr)

    rows = audit(prompts, calls, a.skill, a.family, a.window_min, a.max_len)
    s = summarize(rows)

    print("skill: %s" % a.skill)
    print("vaults: %s" % ", ".join("%s.%s" % (p, d) for p, d, _ in vaults))
    print("since: %s  until: %s  window: %d min" % (
        since.strftime("%Y-%m-%d %H:%M"), a.until.strftime("%Y-%m-%d") if a.until else "-", a.window_min))
    print()
    print("%-24s %6s %6s %6s" % ("family", "asks", "hits", "rate%"))
    for f, d in sorted(s["families"].items()):
        print("%-24s %6d %6d %6.1f" % (f, d["asks"], d["hits"], 100.0 * d["hits"] / d["asks"]))
    print()
    print("%-40s %6s %6s" % ("vault", "asks", "hits"))
    for v, d in sorted(s["vaults"].items()):
        print("%-40s %6d %6d" % (v, d["asks"], d["hits"]))
    print()
    for r in sorted(rows, key=lambda r: (r["vault"], r["ts"])):
        if (a.show == "hits" and not r["hit"]) or (a.show == "misses" and r["hit"]):
            continue
        print("%s  %s  %s  %s  | %s | %s" % (
            r["vault"], r["ts"].strftime("%Y-%m-%d %H:%M"), "HIT " if r["hit"] else "miss",
            ",".join(r["families"]), ",".join(r["other_skills"]),
            re.sub(r"\s+", " ", r["text"])[:160]))
    print()
    print("Read misses by hand: a miss may be a false positive or work done another way.")

    if a.json_path:
        with open(a.json_path, "w") as fh:
            json.dump([dict(r, ts=r["ts"].strftime("%Y-%m-%dT%H:%M:%SZ")) for r in rows], fh, indent=2)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
