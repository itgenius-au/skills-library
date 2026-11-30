"""Tests for audit.py with a fake Drive (no network, no google-auth).

The fake mimics two Google behaviours that matter: a list reply carries nextPageToken only when the request's
`fields` mask asks for it, and a token records which scopes it was minted with.
"""
import csv
import sys
import urllib.parse
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import audit  # noqa: E402
import common  # noqa: E402

ADMIN = "admin@example.com"
SENT = "SENTINEL-RAW-BODY-7731"
ALLOWED_SCOPES = {"drive.metadata.readonly", "admin.directory.user.readonly"}


class FakeApiFailure(RuntimeError):
    pass


class FakeApi:
    def __init__(self):
        self.users = {ADMIN: []}   # admin -> directory users, or an Exception to raise
        self.lists = {}            # (subject, corpora) -> [(status, body), ...] one per page
        self.files = {}            # file id -> (status, body) for files.get
        self.perm_lists = {}       # file id -> [(status, body), ...] one per page
        self.calls = []            # (method, url, subject)
        self.list_qs = []          # parsed query of every files.list
        self.perm_qs = []          # (subject, file id, parsed query) of every permissions.list
        self.scopes = []           # every scope list a token was minted with
        self.bad_token = {}        # subject -> exception to raise
        self.admin = ADMIN

    def token(self, scopes, subject=None):
        subject = subject or self.admin
        scopes = [scopes] if isinstance(scopes, str) else list(scopes)
        self.scopes.append(scopes)
        if subject in self.bad_token:
            raise self.bad_token[subject]
        return subject + "|" + ",".join(scopes)

    def pages(self, url, token, key):
        subject = token.split("|")[0]
        self.calls.append(("GET", url, subject))
        value = self.users[subject]
        if isinstance(value, Exception):
            raise value
        return value

    def call(self, method, url, token, body=None):
        subject = token.split("|")[0]
        self.calls.append((method, url, subject))
        parts = urllib.parse.urlsplit(url)
        qs = dict(urllib.parse.parse_qsl(parts.query))
        path = parts.path.split("/drive/v3", 1)[1]
        if path == "/files":
            self.list_qs.append(qs)
            queue = self.lists.get((subject, qs["corpora"]), [])
            status, reply = queue.pop(0) if queue else (200, {"files": []})
            reply = dict(reply)
            if "nextPageToken" not in qs.get("fields", ""):
                reply.pop("nextPageToken", None)  # Google only sends it when asked
            return status, reply
        if path.endswith("/permissions"):
            fid = path.split("/")[2]
            self.perm_qs.append((subject, fid, qs))
            queue = self.perm_lists.get(fid, [])
            status, reply = queue.pop(0) if queue else (404, {})
            reply = dict(reply)
            if "nextPageToken" not in qs.get("fields", ""):
                reply.pop("nextPageToken", None)
            return status, reply
        fid = path.split("/")[2]
        return self.files.get(fid, (404, {"error": {"errors": [{"reason": "notFound"}]}}))


def anyone(pid="anyoneLink", role="reader", discover=False, details=None):
    p = {"id": pid, "type": "anyone", "role": role, "allowFileDiscovery": discover}
    if details is not None:
        p["permissionDetails"] = details
    return p


def domain_perm(pid="domLink", dom="example.com", role="reader", discover=False):
    return {"id": pid, "type": "domain", "domain": dom, "role": role, "allowFileDiscovery": discover}


def myfile(fid, name="Plan.doc", perms=None, parents=None, owner="u@example.com"):
    f = {"id": fid, "name": name, "mimeType": "application/msword", "modifiedTime": "2025-01-02T03:04:05Z",
         "webViewLink": f"https://drive/{fid}", "owners": [{"emailAddress": owner}], "capabilities": {"canShare": True},
         "permissions": perms if perms is not None else [anyone()]}
    if parents is not None:
        f["parents"] = parents
    return f


def shared_item(fid, name="Shared.pdf", can_share=True, perms=None, drive="D1"):
    f = {"id": fid, "name": name, "mimeType": "application/pdf", "modifiedTime": "2025-02-02T00:00:00Z",
         "webViewLink": f"https://drive/{fid}", "parents": [drive], "driveId": drive,
         "capabilities": {"canShare": can_share}}
    if perms is not None:
        f["permissions"] = perms
    return f


def folder(fid, name, parents=None, perms="absent", **extra):
    body = {"id": fid, "name": name}
    if parents is not None:
        body["parents"] = parents
    if perms != "absent":
        body["permissions"] = perms
    body.update(extra)
    return 200, body


def run(monkeypatch, api, tmp_path, *argv):
    monkeypatch.setattr(audit.common, "Auth", lambda args: api)
    monkeypatch.setattr(sys, "argv", ["audit.py", "--out", str(tmp_path), *argv])
    with pytest.raises(SystemExit) as e:
        audit.main()
    return e.value.code


def rows_of(tmp_path):
    with open(tmp_path / "audit.csv", newline="") as fh:
        return list(csv.DictReader(fh))


def one_user_api(files, user="u@example.com"):
    api = FakeApi()
    api.lists[(user, "user")] = [(200, {"files": files})]
    return api


def test_out_folder_that_does_not_exist_is_created(monkeypatch, tmp_path):
    api = one_user_api([myfile("F1")])
    out = tmp_path / "a" / "b"
    assert run(monkeypatch, api, out, "--user", "u@example.com") == 0
    assert (out / "audit.csv").exists() and (out / "summary.md").exists()


def test_out_folder_that_cannot_be_created_stops_with_exit_2(monkeypatch, tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    built = []
    monkeypatch.setattr(audit.common, "Auth", lambda args: built.append(1) or FakeApi())
    monkeypatch.setattr(sys, "argv", ["audit.py", "--out", str(blocker / "sub"), "--user", "u@example.com"])
    with pytest.raises(SystemExit) as e:
        audit.main()
    assert e.value.code == 2 and built == []


# ---- paging and field masks ----
def test_second_page_is_found_and_every_list_mask_asks_for_next_page_token(monkeypatch, tmp_path):
    api = FakeApi()
    api.lists[("u@example.com", "user")] = [(200, {"files": [myfile("F1")], "nextPageToken": "p2"}),
                                       (200, {"files": [myfile("F2", perms=[anyone("a2")])]})]
    code = run(monkeypatch, api, tmp_path, "--user", "u@example.com")
    assert code == 0
    assert sorted(r["file_id"] for r in rows_of(tmp_path)) == ["F1", "F2"]
    assert api.list_qs and all("nextPageToken" in q["fields"] for q in api.list_qs)
    assert api.list_qs[1]["pageToken"] == "p2"


def test_my_drive_query_is_visibility_not_limited_owner_me_and_supports_all_drives(monkeypatch, tmp_path):
    api = one_user_api([])
    run(monkeypatch, api, tmp_path, "--user", "u@example.com")
    q = api.list_qs[0]
    assert "visibility != 'limited'" in q["q"] and "'me' in owners" in q["q"] and "trashed = false" in q["q"]
    assert q["corpora"] == "user" and q["supportsAllDrives"] == "true"
    assert "permissionDetails" in q["fields"] and "capabilities(canShare)" in q["fields"]


def test_audit_mints_only_metadata_scopes_and_only_reads(monkeypatch, tmp_path):
    api = FakeApi()
    api.users[ADMIN] = [{"primaryEmail": "u@example.com"}]
    api.lists[("u@example.com", "user")] = [(200, {"files": [myfile("F1")]})]
    run(monkeypatch, api, tmp_path, "--tenant-admin", ADMIN)
    assert api.scopes, "no token was minted"
    for scopes in api.scopes:
        assert set(scopes) <= ALLOWED_SCOPES
    assert {"drive.metadata.readonly"} in [set(s) for s in api.scopes]
    assert all(m == "GET" for m, _, _ in api.calls)


def test_non_link_permissions_are_not_rows(monkeypatch, tmp_path):
    user_perm = {"id": "x", "type": "user", "role": "writer", "emailAddress": "a@example.com"}
    api = one_user_api([myfile("F1", perms=[user_perm, domain_perm()])])
    run(monkeypatch, api, tmp_path, "--user", "u@example.com")
    rows = rows_of(tmp_path)
    assert [(r["link_type"], r["permission_id"]) for r in rows] == [("domain", "domLink")]
    assert rows[0]["domain"] == "example.com" and rows[0]["role"] == "reader"


def test_row_columns_and_values(monkeypatch, tmp_path):
    api = one_user_api([myfile("F1", name="Plan.doc", parents=["P1"], perms=[anyone(discover=True, role="writer")])])
    api.files["P1"] = folder("P1", "Docs", parents=["R"], perms=[])
    api.files["R"] = folder("R", "My Drive", perms=[])
    run(monkeypatch, api, tmp_path, "--user", "u@example.com")
    r = rows_of(tmp_path)[0]
    assert list(r) == common.COLUMNS
    assert (r["tenant"], r["owner"], r["acted_as"], r["file_id"], r["name"]) == ("example.com", "u@example.com", "u@example.com", "F1", "Plan.doc")
    assert (r["link_type"], r["discoverable"], r["role"], r["permission_id"]) == ("anyone", "true", "writer", "anyoneLink")
    assert r["path"] == "My Drive/Docs" and r["url"] == "https://drive/F1" and r["modified"] == "2025-01-02T03:04:05Z"


# ---- inheritance ----
def test_my_drive_file_under_public_folder_is_inherited_yes(monkeypatch, tmp_path):
    api = one_user_api([myfile("F1", parents=["P1"])])
    api.files["P1"] = folder("P1", "Public", parents=["R"], perms=[anyone("fold")])
    api.files["R"] = folder("R", "My Drive", perms=[])
    run(monkeypatch, api, tmp_path, "--user", "u@example.com")
    r = rows_of(tmp_path)[0]
    assert (r["inherited"], r["inherited_from"]) == ("yes", "P1")


def test_my_drive_explicit_direct_detail_wins_over_a_public_parent(monkeypatch, tmp_path):
    # The permission carries its own details with a direct entry: it is direct, whatever the parent holds.
    perm = anyone(details=[{"inherited": False}, {"inherited": True}])
    api = one_user_api([myfile("F1", parents=["P1"], perms=[perm])])
    api.files["P1"] = folder("P1", "Public", parents=["R"], perms=[anyone("fold")])
    api.files["R"] = folder("R", "My Drive", perms=[])
    run(monkeypatch, api, tmp_path, "--user", "u@example.com")
    r = rows_of(tmp_path)[0]
    assert (r["inherited"], r["inherited_from"]) == ("no", "")


def test_my_drive_explicit_inherited_details_win_over_a_private_parent(monkeypatch, tmp_path):
    # Every detail says inherited: the details decide, not the ancestor walk.
    perm = anyone(details=[{"inherited": True}])
    api = one_user_api([myfile("F1", parents=["P1"], perms=[perm])])
    api.files["P1"] = folder("P1", "Private", parents=["R"], perms=[])
    api.files["R"] = folder("R", "My Drive", perms=[])
    run(monkeypatch, api, tmp_path, "--user", "u@example.com")
    assert rows_of(tmp_path)[0]["inherited"] == "yes"


def test_my_drive_file_under_private_folder_is_inherited_no(monkeypatch, tmp_path):
    api = one_user_api([myfile("F1", parents=["P1"])])
    api.files["P1"] = folder("P1", "Private", parents=["R"], perms=[{"type": "user"}])
    api.files["R"] = folder("R", "My Drive", perms=[{"type": "user"}])
    run(monkeypatch, api, tmp_path, "--user", "u@example.com")
    r = rows_of(tmp_path)[0]
    assert (r["inherited"], r["inherited_from"]) == ("no", "")


def test_link_on_a_far_ancestor_is_found(monkeypatch, tmp_path):
    api = one_user_api([myfile("F1", parents=["A"])])
    api.files["A"] = folder("A", "A", parents=["B"], perms=[{"type": "user"}])
    api.files["B"] = folder("B", "B", parents=["R"], perms=[anyone("far")])
    api.files["R"] = folder("R", "My Drive", perms=[])
    run(monkeypatch, api, tmp_path, "--user", "u@example.com")
    r = rows_of(tmp_path)[0]
    assert (r["inherited"], r["inherited_from"]) == ("yes", "B")


def test_unreadable_ancestor_is_unknown_and_path_has_question_mark(monkeypatch, tmp_path):
    api = one_user_api([myfile("F1", parents=["P1"])])
    api.files["P1"] = (403, {"error": {"errors": [{"reason": "forbidden"}]}})
    code = run(monkeypatch, api, tmp_path, "--user", "u@example.com")
    r = rows_of(tmp_path)[0]
    assert r["inherited"] == "unknown" and r["path"] == "?"
    assert code == 0  # a failed path lookup does not fail the run


def test_ancestor_reply_without_permissions_key_is_unknown(monkeypatch, tmp_path):
    api = one_user_api([myfile("F1", parents=["P1"])])
    api.files["P1"] = folder("P1", "Odd", parents=["R"])  # 200 but no permissions key
    api.files["R"] = folder("R", "My Drive", perms=[])
    run(monkeypatch, api, tmp_path, "--user", "u@example.com")
    assert rows_of(tmp_path)[0]["inherited"] == "unknown"


def test_inherited_permissions_disabled_stops_the_walk(monkeypatch, tmp_path):
    api = one_user_api([myfile("F1", parents=["A"])])
    api.files["A"] = folder("A", "Limited", parents=["B"], perms=[{"type": "user"}], inheritedPermissionsDisabled=True)
    api.files["B"] = folder("B", "Above", parents=["R"], perms=[anyone("above")])
    api.files["R"] = folder("R", "My Drive", perms=[])
    run(monkeypatch, api, tmp_path, "--user", "u@example.com")
    assert rows_of(tmp_path)[0]["inherited"] == "no"


def test_a_limited_folder_that_holds_the_link_itself_is_still_the_source(monkeypatch, tmp_path):
    api = one_user_api([myfile("F1", parents=["A"])])
    api.files["A"] = folder("A", "Limited", parents=["B"], perms=[anyone("own")], inheritedPermissionsDisabled=True)
    run(monkeypatch, api, tmp_path, "--user", "u@example.com")
    r = rows_of(tmp_path)[0]
    assert (r["inherited"], r["inherited_from"]) == ("yes", "A")


def test_target_with_inherited_permissions_disabled_is_direct(monkeypatch, tmp_path):
    f = myfile("F1", parents=["P1"])
    f["inheritedPermissionsDisabled"] = True
    api = one_user_api([f])
    api.files["P1"] = folder("P1", "Public", parents=["R"], perms=[anyone("fold")])
    api.files["R"] = folder("R", "My Drive", perms=[])
    run(monkeypatch, api, tmp_path, "--user", "u@example.com")
    r = rows_of(tmp_path)[0]
    assert (r["inherited"], r["inherited_from"]) == ("no", "")
    assert "inheritedPermissionsDisabled" in api.list_qs[0]["fields"]


def test_disabled_ancestor_with_unreadable_permissions_stops_the_walk_as_unknown(monkeypatch, tmp_path):
    api = one_user_api([myfile("F1", parents=["A"])])
    api.files["A"] = folder("A", "Limited", parents=["B"], inheritedPermissionsDisabled=True)  # no permissions key
    api.files["B"] = folder("B", "Above", parents=["R"], perms=[anyone("above")])
    api.files["R"] = folder("R", "My Drive", perms=[])
    run(monkeypatch, api, tmp_path, "--user", "u@example.com")
    r = rows_of(tmp_path)[0]
    assert (r["inherited"], r["inherited_from"]) == ("unknown", "")


def test_domain_link_inherits_only_from_the_same_domain(monkeypatch, tmp_path):
    for parent_domain, want in (("other.com", "no"), ("example.com", "yes")):
        api = one_user_api([myfile("F1", parents=["P1"], perms=[domain_perm()])])
        api.files["P1"] = folder("P1", "P", parents=["R"], perms=[domain_perm("d", dom=parent_domain)])
        api.files["R"] = folder("R", "My Drive", perms=[])
        out = tmp_path / parent_domain
        out.mkdir()
        run(monkeypatch, api, out, "--user", "u@example.com")
        assert rows_of(out)[0]["inherited"] == want, parent_domain


def test_shared_drive_permission_details_inherited_true_is_yes(monkeypatch, tmp_path):
    api = FakeApi()
    api.users[ADMIN] = [{"primaryEmail": "u@example.com"}]
    api.lists[("u@example.com", "allDrives")] = [(200, {"files": [shared_item("S1", perms=[
        anyone("sl", details=[{"inherited": True, "inheritedFrom": "FOLD"}])])]})]
    run(monkeypatch, api, tmp_path, "--tenant-admin", ADMIN)
    r = rows_of(tmp_path)[0]
    assert (r["inherited"], r["inherited_from"], r["drive_id"]) == ("yes", "FOLD", "D1")


def test_dual_detail_permission_is_direct(monkeypatch, tmp_path):
    api = FakeApi()
    api.users[ADMIN] = [{"primaryEmail": "u@example.com"}]
    both = [{"inherited": True, "inheritedFrom": "FOLD"}, {"inherited": False}]
    api.lists[("u@example.com", "allDrives")] = [(200, {"files": [shared_item("S1", perms=[anyone("sl", details=both)])]})]
    run(monkeypatch, api, tmp_path, "--tenant-admin", ADMIN)
    assert rows_of(tmp_path)[0]["inherited"] == "no"


# ---- shared drives ----
def test_shared_drive_item_without_permissions_pages_permissions_list_as_the_sharer(monkeypatch, tmp_path):
    api = FakeApi()
    api.users[ADMIN] = [{"primaryEmail": "u1@example.com"}, {"primaryEmail": "u2@example.com"}]
    api.lists[("u1@example.com", "allDrives")] = [(200, {"files": [shared_item("S1", can_share=False)]})]
    api.lists[("u2@example.com", "allDrives")] = [(200, {"files": [shared_item("S1", can_share=True)]})]
    api.perm_lists["S1"] = [(200, {"permissions": [{"id": "m", "type": "user"}], "nextPageToken": "n2"}),
                            (200, {"permissions": [anyone("pg2", details=[{"inherited": False}])]})]
    code = run(monkeypatch, api, tmp_path, "--tenant-admin", ADMIN)
    assert code == 0
    rows = rows_of(tmp_path)
    assert [(r["file_id"], r["permission_id"], r["acted_as"], r["inherited"]) for r in rows] == [("S1", "pg2", "u2@example.com", "no")]
    subject, fid, qs = api.perm_qs[0]
    assert subject == "u2@example.com" and qs["supportsAllDrives"] == "true"
    for part in ("nextPageToken", "permissions(", "permissionDetails", "inheritedFrom"):
        assert part in qs["fields"]
    assert api.perm_qs[1][2]["pageToken"] == "n2"


def test_shared_item_with_no_sharer_has_empty_acted_as(monkeypatch, tmp_path):
    api = FakeApi()
    api.users[ADMIN] = [{"primaryEmail": "u1@example.com"}]
    api.lists[("u1@example.com", "allDrives")] = [(200, {"files": [shared_item("S1", can_share=False)]})]
    api.perm_lists["S1"] = [(200, {"permissions": [anyone("p")]})]
    run(monkeypatch, api, tmp_path, "--tenant-admin", ADMIN)
    r = rows_of(tmp_path)[0]
    assert r["acted_as"] == "" and api.perm_qs[0][0] == "u1@example.com"  # read as the user that saw it


def test_failed_permissions_fallback_exits_1(monkeypatch, tmp_path, capsys):
    api = FakeApi()
    api.users[ADMIN] = [{"primaryEmail": "u1@example.com"}]
    api.lists[("u1@example.com", "allDrives")] = [(200, {"files": [shared_item("S1")]})]
    api.perm_lists["S1"] = [(500, {"error": {"errors": [{"reason": "backendError"}]}})]
    assert run(monkeypatch, api, tmp_path, "--tenant-admin", ADMIN) == 1
    assert "S1" in capsys.readouterr().out


def test_shared_item_seen_by_two_users_is_one_row_set(monkeypatch, tmp_path):
    api = FakeApi()
    api.users[ADMIN] = [{"primaryEmail": "u1@example.com"}, {"primaryEmail": "u2@example.com"}]
    for u in ("u1@example.com", "u2@example.com"):
        api.lists[(u, "allDrives")] = [(200, {"files": [shared_item("S1", perms=[anyone("p")])]})]
    run(monkeypatch, api, tmp_path, "--tenant-admin", ADMIN)
    assert len(rows_of(tmp_path)) == 1


def test_all_drives_leg_keeps_only_items_with_a_drive_id(monkeypatch, tmp_path):
    api = FakeApi()
    api.users[ADMIN] = [{"primaryEmail": "u1@example.com"}]
    plain = myfile("MINE", perms=[anyone("p")])  # no driveId: the My Drive leg owns it
    api.lists[("u1@example.com", "allDrives")] = [(200, {"files": [plain, shared_item("S1", perms=[anyone("q")])]})]
    run(monkeypatch, api, tmp_path, "--tenant-admin", ADMIN)
    assert [r["file_id"] for r in rows_of(tmp_path)] == ["S1"]
    q = [x for x in api.list_qs if x["corpora"] == "allDrives"][0]
    assert q["includeItemsFromAllDrives"] == "true" and q["supportsAllDrives"] == "true"
    assert "visibility != 'limited'" in q["q"] and "'me' in owners" not in q["q"]


def test_all_drives_incomplete_search_keeps_my_drive_rows_and_exits_1(monkeypatch, tmp_path):
    api = FakeApi()
    api.users[ADMIN] = [{"primaryEmail": "u1@example.com"}]
    api.lists[("u1@example.com", "user")] = [(200, {"files": [myfile("F1")]})]
    api.lists[("u1@example.com", "allDrives")] = [(200, {"files": [], "incompleteSearch": True})]
    assert run(monkeypatch, api, tmp_path, "--tenant-admin", ADMIN) == 1
    assert [r["file_id"] for r in rows_of(tmp_path)] == ["F1"]


def test_my_drive_failure_does_not_stop_the_all_drives_leg(monkeypatch, tmp_path):
    api = FakeApi()
    api.users[ADMIN] = [{"primaryEmail": "u1@example.com"}]
    api.lists[("u1@example.com", "user")] = [(200, {"files": [], "incompleteSearch": True})]
    api.lists[("u1@example.com", "allDrives")] = [(200, {"files": [shared_item("S1", perms=[anyone("q")])]})]
    assert run(monkeypatch, api, tmp_path, "--tenant-admin", ADMIN) == 1
    assert [r["file_id"] for r in rows_of(tmp_path)] == ["S1"]


def test_user_mode_does_not_run_the_all_drives_leg(monkeypatch, tmp_path):
    api = one_user_api([])
    run(monkeypatch, api, tmp_path, "--user", "u@example.com")
    assert [q["corpora"] for q in api.list_qs] == ["user"]


def test_tenant_summary_states_the_coverage_limit(monkeypatch, tmp_path):
    api = FakeApi()
    api.users[ADMIN] = [{"primaryEmail": "u1@example.com"}]
    run(monkeypatch, api, tmp_path, "--tenant-admin", ADMIN)
    assert "shared drive with no member" in (tmp_path / "summary.md").read_text()


# ---- failures and controls ----
def test_failed_user_exits_1_and_audit_csv_is_still_written(monkeypatch, tmp_path, capsys):
    api = FakeApi()
    api.users[ADMIN] = [{"primaryEmail": "good@example.com"}, {"primaryEmail": "bad@example.com"}]
    api.lists[("good@example.com", "user")] = [(200, {"files": [myfile("F1", owner="good@example.com")]})]
    api.bad_token["bad@example.com"] = RuntimeError("unauthorized_client")
    assert run(monkeypatch, api, tmp_path, "--tenant-admin", ADMIN) == 1
    assert [r["file_id"] for r in rows_of(tmp_path)] == ["F1"]
    assert "bad@example.com" in capsys.readouterr().out
    assert "bad@example.com" in (tmp_path / "summary.md").read_text()


def test_suspended_users_are_scanned_too(monkeypatch, tmp_path):
    api = FakeApi()
    api.users[ADMIN] = [{"primaryEmail": "gone@example.com", "suspended": True}]
    api.lists[("gone@example.com", "user")] = [(200, {"files": [myfile("F9", owner="gone@example.com")]})]
    run(monkeypatch, api, tmp_path, "--tenant-admin", ADMIN)
    assert [r["file_id"] for r in rows_of(tmp_path)] == ["F9"]
    url = [u for m, u, s in api.calls if "directory" in u][0]
    assert "customer=my_customer" in url


def test_failed_tenant_exits_1(monkeypatch, tmp_path):
    api = FakeApi()
    api.users[ADMIN] = FakeApiFailure("GET x failed: HTTP 403 nope")
    assert run(monkeypatch, api, tmp_path, "--tenant-admin", ADMIN) == 1
    assert (tmp_path / "audit.csv").exists()


def test_missing_control_exits_1_and_present_control_exits_0(monkeypatch, tmp_path):
    api = one_user_api([myfile("F1")])
    assert run(monkeypatch, api, tmp_path, "--user", "u@example.com", "--control", "NOPE") == 1
    ok = tmp_path / "ok"
    ok.mkdir()
    api = one_user_api([myfile("F1")])
    assert run(monkeypatch, api, ok, "--user", "u@example.com", "--control", "F1") == 0


def test_neither_user_nor_tenant_admin_is_a_usage_error(monkeypatch, tmp_path):
    assert run(monkeypatch, FakeApi(), tmp_path) == 2


@pytest.mark.parametrize("case", ["pages", "token", "raw", "json"])
def test_failure_text_never_holds_a_raw_body(monkeypatch, tmp_path, capsys, case):
    api = FakeApi()
    api.users[ADMIN] = [{"primaryEmail": "u@example.com"}]
    if case == "pages":  # the Auth.pages() path: an error whose text embeds the reply body
        api.users[ADMIN] = FakeApiFailure('GET https://x failed: HTTP 403 {"error": {"errors": [{"reason": "forbidden"}], '
                                        f'"message": "{SENT}"}}}} {SENT}')
        want = "HTTP 403"
    elif case == "token":
        api.bad_token["u@example.com"] = RuntimeError(SENT)
        want = "RuntimeError"
    elif case == "raw":
        api.lists[("u@example.com", "user")] = [(500, {"error_text": SENT * 20})]
        want = "HTTP 500"
    else:
        api.lists[("u@example.com", "user")] = [(403, {"error": {"errors": [{"reason": "forbidden"}], "details": SENT}})]
        want = "forbidden"
    assert run(monkeypatch, api, tmp_path, "--tenant-admin", ADMIN) == 1
    out, err = capsys.readouterr()
    summary = (tmp_path / "summary.md").read_text()
    csv_text = (tmp_path / "audit.csv").read_text()
    for text in (out, err, summary, csv_text):
        assert SENT not in text
    assert want in summary
    # failure entries sit under the "## Failures" heading, one "- " line each
    block = summary.split("## Failures", 1)[1].split("\n## ", 1)[0]
    entries = [ln for ln in block.splitlines() if ln.startswith("- ")]
    assert entries, "no failure entries found in summary.md"
    for line in entries:
        assert len(line) <= 160 and SENT not in line


def test_api_reason_never_returns_the_upstream_message():
    assert common.api_reason({"error": {"message": SENT}}) == ""
    assert common.api_reason({"error": {"errors": [{"reason": "bad reason!"}], "message": SENT}}) == ""
    assert common.http_text(403, {"error": {"message": SENT}}) == "HTTP 403"
    assert common.api_reason({"error": {"errors": [{"reason": "forbidden"}], "message": SENT}}) == "forbidden"


def test_permission_url_quotes_both_ids():
    url = common.permission_url("a/b?c", "p#1")
    assert "/files/a%2Fb%3Fc/permissions/p%231?" in url


def test_safe_error_is_capped_at_160_chars():
    class Big(RuntimeError):
        pass
    text = common.safe_error(Big("HTTP 500 " + "x" * 1000), "label " * 50)
    assert len(text) <= 160


# ---- sensitive names ----
@pytest.mark.parametrize("name,expected", [
    ("photo_id.jpg", ["id"]),
    ("Passport scan.pdf", ["passport"]),
    ("customer list export.csv", ["customer export"]),
    ("Driver Licence.png", ["licence"]),
    ("US license front.jpg", ["licence"]),
    ("Employee ID.pdf", ["id"]),
    ("Tax return 2025.pdf", ["tax"]),
    ("Payroll March.xlsx", ["payroll"]),
    ("Bank statement.pdf", ["bank"]),
    ("Signed contract.pdf", ["contract"]),
    ("Proof of identity.pdf", ["identity"]),
    ("Ideas.doc", []),
    ("video notes.mp4", []),
    ("syntax.txt", []),
    ("Customer notes.doc", []),
    ("Export of logs.csv", []),
])
def test_sensitive_matcher(name, expected):
    assert audit.sensitive_words(name) == expected


def test_sensitive_column_and_summary_list(monkeypatch, tmp_path):
    api = one_user_api([myfile("F1", name="Passport scan.pdf"), myfile("F2", name="Ideas.doc", perms=[anyone("b")])])
    run(monkeypatch, api, tmp_path, "--user", "u@example.com")
    by_id = {r["file_id"]: r for r in rows_of(tmp_path)}
    assert by_id["F1"]["sensitive"] == "passport" and by_id["F2"]["sensitive"] == ""
    summary = (tmp_path / "summary.md").read_text()
    assert "Passport scan.pdf" in summary and "Ideas.doc" not in summary
