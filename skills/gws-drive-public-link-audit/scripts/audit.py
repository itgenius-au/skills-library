#!/usr/bin/env python3
"""Read-only: find Drive files shared with anyone or a whole domain (metadata only; file content is never opened).

Usage: audit.py --user <email> | --tenant-admin ADMIN [--tenant-admin ...]
                --out <dir> [--control <file id> ...] [--key-file PATH --admin A]

`--user` scans that user's My Drive. `--tenant-admin` lists every user of the tenant (suspended included), scans each My Drive,
then scans the shared drives each user can see. The tokens carry drive.metadata.readonly (and the Directory user scope to list
users), so the API itself refuses to hand over content. Writes audit.csv and summary.md in --out, even when a user failed.
Exit 0 = complete run, 1 = a user, leg, tenant or control failed (the result is not a full inventory), 2 = usage or setup.
"""
import argparse
import collections
import concurrent.futures as cf
import csv
import datetime
import os
import re
import sys
import urllib.parse

import common

MY_QUERY = "visibility != 'limited' and 'me' in owners and trashed = false"
ALL_QUERY = "visibility != 'limited' and trashed = false"
FILE_FIELDS = ("nextPageToken,files(id,name,mimeType,modifiedTime,webViewLink,parents,driveId,owners(emailAddress),"
               "capabilities(canShare),inheritedPermissionsDisabled,permissions(" + common.PERM_FIELDS_DETAILS + "))")
ANCESTOR_FIELDS = "id,name,parents,permissions(type,domain),inheritedPermissionsDisabled"
MAX_DEPTH = 20
COVERAGE_LIMIT = "a shared drive with no member in the tenant is not seen (Drive lists shared drives only through a member)."

# (label, pattern). Short words need a non-letter before them so "syntax", "video" and "Ideas" do not match.
# `id` also matches in snake_case (photo_id.jpg), which a plain word boundary would miss.
SENSITIVE = [
    ("passport", re.compile(r"passport", re.I)),
    ("licence", re.compile(r"licen[cs]e", re.I)),
    ("id", re.compile(r"(?<![A-Za-z0-9])id(?![A-Za-z0-9])", re.I)),
    ("identity", re.compile(r"identity", re.I)),
    ("tax", re.compile(r"(?<![A-Za-z])tax", re.I)),
    ("payroll", re.compile(r"payroll", re.I)),
    ("bank", re.compile(r"(?<![A-Za-z])bank", re.I)),
    ("contract", re.compile(r"contract", re.I)),
]


def sensitive_words(name):
    """Labels of the sensitive words found in a file name, in a fixed order."""
    hits = [label for label, rx in SENSITIVE if rx.search(name)]
    if re.search("customer", name, re.I) and re.search("export", name, re.I):
        hits.append("customer export")
    return hits


def details_inherited(perm):
    """(inherited, from) from a permission's own details. permissionDetails is a list: direct if any entry says inherited false."""
    flags = [d.get("inherited") for d in perm.get("permissionDetails") or [] if isinstance(d, dict)]
    if any(f is False for f in flags):
        return "no", ""
    if flags and all(f is True for f in flags):
        src = next((d.get("inheritedFrom") for d in perm["permissionDetails"] if d.get("inheritedFrom")), "")
        return "yes", src
    return "unknown", ""


class Ancestors:
    """Cached files.get walk up the parent chain (one cache per run, keyed by who reads)."""

    def __init__(self, auth):
        self.auth, self.cache = auth, {}

    def get(self, subject, token, fid):
        key = (subject, fid)
        if key not in self.cache:
            q = urllib.parse.urlencode(dict(fields=ANCESTOR_FIELDS, supportsAllDrives="true"))
            self.cache[key] = self.auth.call("GET", f"{common.DRIVE}/files/{urllib.parse.quote(fid)}?{q}", token)
        return self.cache[key]

    def chain(self, subject, token, parent_id):
        """Ancestors nearest first as dicts. A failed read ends the chain with ok=False. Returns (chain, capped)."""
        out, seen, nxt = [], set(), parent_id
        while nxt and nxt not in seen:
            if len(out) >= MAX_DEPTH:
                return out, True
            seen.add(nxt)
            status, body = self.get(subject, token, nxt)
            if status != 200 or not isinstance(body, dict):
                out.append(dict(id=nxt, ok=False, name="?", perms=None, disabled=False))
                break
            perms = body.get("permissions")
            out.append(dict(id=nxt, ok=True, name=body.get("name") or "?", disabled=bool(body.get("inheritedPermissionsDisabled")),
                            perms=perms if isinstance(perms, list) else None))
            nxt = (body.get("parents") or [None])[0]
        return out, False


def inheritance(chain, capped, ptype, pdomain):
    """My Drive rows carry no permissionDetails, so read the ancestors: yes (with the ancestor id), no, or unknown."""
    unknown = False
    for a in chain:
        if a["perms"] is None:
            if a["disabled"]:  # limited access: the walk ends here even though we cannot read it
                return "unknown", ""
            unknown = True  # could not read it (or the reply had no permissions): cannot rule it out
            continue
        for p in a["perms"]:
            if p.get("type") == ptype and (ptype == "anyone" or p.get("domain") == pdomain):
                return "yes", a["id"]
        if a["disabled"]:  # limited access: nothing above this folder is inherited
            return ("unknown" if unknown else "no"), ""
    return ("unknown" if unknown or capped else "no"), ""


def make_rows(anc, tenant, owner, acted_as, reader, token, f, perms):
    """One row per anyone/domain permission of file f. `reader` is who the metadata reads run as."""
    links = [p for p in perms if p.get("type") in common.LINK_TYPES]
    if not links:
        return []
    chain, capped = anc.chain(reader, token, (f.get("parents") or [None])[0])
    path = "/".join(a["name"] for a in reversed(chain))
    rows = []
    for p in links:
        if f.get("driveId") or p.get("permissionDetails"):  # explicit details decide, on My Drive too
            inh, frm = details_inherited(p)
        elif f.get("inheritedPermissionsDisabled") is True:  # limited access on the file itself: nothing above applies
            inh, frm = "no", ""
        else:
            inh, frm = inheritance(chain, capped, p["type"], p.get("domain"))
        disc = p.get("allowFileDiscovery")
        rows.append(dict(
            tenant=tenant, owner=owner, drive_id=f.get("driveId", ""), acted_as=acted_as, file_id=f["id"], name=f.get("name", ""),
            mime_type=f.get("mimeType", ""), modified=f.get("modifiedTime", ""), link_type=p["type"],
            discoverable="" if disc is None else str(bool(disc)).lower(), role=p.get("role", ""), domain=p.get("domain", ""),
            inherited=inh, inherited_from=frm, permission_id=p.get("id", ""), path=path,
            sensitive=";".join(sensitive_words(f.get("name", ""))), url=f.get("webViewLink", "")))
    return rows


def permissions_of(auth, token, f):
    """Embedded permissions, else permissions.list (a shared-drive item comes back without them)."""
    if isinstance(f.get("permissions"), list):
        return f["permissions"]
    return common.list_permissions(auth, token, f["id"])


def scan_user(auth, anc, tenant, email, with_shared):
    """My Drive leg and (tenant mode) allDrives leg for one user. The two legs fail separately."""
    res = dict(email=email, rows=[], shared=[], fails=[])
    try:
        token = auth.token([common.SCOPE_META], subject=email)
    except Exception as e:
        res["fails"].append((email, "token", common.safe_error(e)))
        return res
    try:
        files = common.list_files(auth, token, dict(q=MY_QUERY, corpora="user", pageSize=1000, fields=FILE_FIELDS))
    except Exception as e:
        res["fails"].append((email, "My Drive", common.safe_error(e)))
        files = []
    for f in files:
        try:
            res["rows"] += make_rows(anc, tenant, email, email, email, token, f, permissions_of(auth, token, f))
        except Exception as e:
            res["fails"].append((email, f"file {f.get('id')}", common.safe_error(e)))
    if with_shared:
        try:
            items = common.list_files(auth, token, dict(q=ALL_QUERY, corpora="allDrives", includeItemsFromAllDrives="true",
                                                        pageSize=1000, fields=FILE_FIELDS))
            res["shared"] = [f for f in items if f.get("driveId")]
        except Exception as e:
            res["fails"].append((email, "allDrives", common.safe_error(e)))
    return res


def shared_rows(auth, anc, tenant, merged):
    """Rows (and failures) for one merged shared-drive item: read as the sharer, else as the user that saw it."""
    f, sharer, seen_by = merged["f"], merged["sharer"], merged["seen_by"]
    reader = sharer or seen_by
    try:
        token = auth.token([common.SCOPE_META], subject=reader)
        return make_rows(anc, tenant, "", sharer or "", reader, token, f, permissions_of(auth, token, f)), None
    except Exception as e:
        return [], (f"file {f['id']}", "permissions", common.safe_error(e))


def merge_shared(results):
    """Merge shared-drive items by file id across users. acted_as = the first user (sorted) whose canShare is true."""
    merged = {}
    for res in results:
        for f in res["shared"]:
            m = merged.setdefault(f["id"], dict(f=f, sharer=None, seen_by=res["email"]))
            if m["sharer"] is None and (f.get("capabilities") or {}).get("canShare"):
                m["sharer"] = res["email"]
    return list(merged.values())


def list_tenant_users(auth, admin):
    token = auth.token([common.SCOPE_DIRECTORY], subject=admin)
    url = common.DIRECTORY_USERS + "?" + urllib.parse.urlencode(dict(customer="my_customer", maxResults=500, projection="basic"))
    return sorted(u["primaryEmail"] for u in auth.pages(url, token, "users"))  # suspended users are in this list


def md(text):
    return " ".join(str(text).split()).replace("|", "\\|")


def write_outputs(out_dir, rows, fails, controls, tenant_mode, users_scanned):
    with open(f"{out_dir}/audit.csv", "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=common.COLUMNS)
        w.writeheader()
        w.writerows(rows)
    ok = not fails and all(controls.values())
    lines = ["# Public link audit", "",
             f"Run: {datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}. "
             f"Users scanned: {users_scanned}. Link rows: {len(rows)}.",
             f"Status: {'COMPLETE' if ok else 'INCOMPLETE - do not read this as a full inventory'}.", ""]
    lines.append("Coverage limit: " + COVERAGE_LIMIT if tenant_mode else "Coverage limit: user mode scans My Drive only; shared drives are not scanned.")
    lines.append("")

    def table(title, counter):
        lines.extend([f"## {title}", "", "| value | rows |", "|---|---|"])
        lines.extend(f"| {md(k) or '(none)'} | {n} |" for k, n in sorted(counter.items()))
        lines.append("")

    table("By tenant", collections.Counter(r["tenant"] for r in rows))
    table("By link type", collections.Counter(r["link_type"] for r in rows))
    table("By inherited", collections.Counter(r["inherited"] for r in rows))
    table("Sensitive", collections.Counter("sensitive" if r["sensitive"] else "other" for r in rows))
    sens = [r for r in rows if r["sensitive"]]
    lines.extend(["## Sensitive rows", ""])
    if sens:
        lines.extend(["| owner | name | words | link | role | inherited | path | file id |", "|---|---|---|---|---|---|---|---|"])
        lines.extend(f"| {md(r['owner'] or r['drive_id'])} | {md(r['name'])} | {md(r['sensitive'])} | {r['link_type']} | {r['role']} | "
                     f"{r['inherited']} | {md(r['path'])} | {r['file_id']} |" for r in sens)
    else:
        lines.append("None.")
    lines.extend(["", "## Failures", ""])
    lines.extend([f"- {md(who)} ({md(leg)}): {md(text)}" for who, leg, text in fails] or ["None."])
    lines.extend(["", "## Controls", ""])
    lines.extend([f"- {c}: {'found' if found else 'MISSING'}" for c, found in controls.items()] or ["None given."])
    with open(f"{out_dir}/summary.md", "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--user", help="scan this one user's My Drive")
    ap.add_argument("--tenant-admin", action="append", default=[], help="an admin of each tenant to scan (repeatable)")
    ap.add_argument("--control", action="append", default=[], help="a file id that must appear in the result (repeatable)")
    ap.add_argument("--out", required=True, help="folder for audit.csv and summary.md")
    ap.add_argument("--workers", type=int, default=12)
    common.add_auth_args(ap)
    args = ap.parse_args()
    if not args.user and not args.tenant_admin:
        ap.error("give --user <email> or --tenant-admin <admin> (or both)")
    try:
        os.makedirs(args.out, exist_ok=True)  # before any scan, so a full run cannot end without its CSV
    except OSError as e:
        common.stop(f"cannot create --out ({type(e).__name__})")
    auth = common.Auth(args)
    anc = Ancestors(auth)
    fails, tasks = [], []  # tasks: (tenant, email, with_shared)
    if args.user:
        tasks.append((args.user.split("@")[-1], args.user, False))
    for admin in args.tenant_admin:
        tenant = admin.split("@")[-1]
        try:
            users = list_tenant_users(auth, admin)
            print("tenant", tenant, "users", len(users))
            tasks += [(tenant, u, True) for u in users]
        except Exception as e:
            fails.append((tenant, "tenant", common.safe_error(e)))
    rows = []
    with cf.ThreadPoolExecutor(args.workers) as ex:
        results = list(ex.map(lambda t: (t[0], scan_user(auth, anc, *t)), tasks))
        by_tenant = collections.defaultdict(list)
        for tenant, res in results:
            rows += res["rows"]
            fails += res["fails"]
            if res["shared"]:
                by_tenant[tenant].append(res)
        jobs = [(tenant, m) for tenant, rs in by_tenant.items() for m in merge_shared(rs)]
        for (tenant, _), (got, fail) in zip(jobs, ex.map(lambda j: shared_rows(auth, anc, j[0], j[1]), jobs)):
            rows += got
            if fail:
                fails.append(fail)
    rows.sort(key=lambda r: (r["tenant"], r["owner"], r["name"].lower(), r["file_id"], r["permission_id"]))
    controls = {c: any(r["file_id"] == c for r in rows) for c in args.control}
    write_outputs(args.out, rows, fails, controls, bool(args.tenant_admin), len(tasks))
    print("users scanned", len(tasks), "link rows", len(rows), "failures", len(fails))
    for who, leg, text in fails:
        print("FAIL", who, leg, text)
    for c, found in controls.items():
        print("CONTROL", c, "found" if found else "MISSING")
    sys.exit(0 if not fails and all(controls.values()) else 1)


if __name__ == "__main__":
    main()
