"""Tests for fix.py and undo.py with a fake Drive (no network, no google-auth)."""
import csv
import json
import os
import sys
import urllib.parse
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import common  # noqa: E402
import fix  # noqa: E402
import undo  # noqa: E402

SENT = "SENTINEL-RAW-BODY-9912"


class FakeApi:
    def __init__(self, log_path=None):
        self.log_path = log_path
        self.events = []          # ordered: ("token", subject, scopes), ("fsync",), (method, path, subject, body)
        self.get_replies = {}     # permission id -> [(status, body), ...]; the last one repeats
        self.delete_status = {}   # permission id -> status (default 204)
        self.create_status = 200
        self.log_at_delete = []   # undo-log text at the moment each DELETE ran
        self.perm_pages = {}      # file id -> [(status, body), ...] for permissions.list
        self.list_qs = []

    def token(self, scopes, subject=None):
        scopes = [scopes] if isinstance(scopes, str) else list(scopes)
        self.events.append(("token", subject, tuple(scopes)))
        return f"{subject}|{','.join(scopes)}"

    def methods(self):
        return [e[0] for e in self.events if e[0] in ("GET", "POST", "DELETE", "PATCH", "PUT")]

    def call(self, method, url, token, body=None):
        subject = token.split("|")[0]
        parts = urllib.parse.urlsplit(url)
        qs = dict(urllib.parse.parse_qsl(parts.query))
        path = parts.path.split("/drive/v3", 1)[1]
        self.events.append((method, path, subject, body))
        segs = path.split("/")  # '', files, <fid>, permissions[, <pid>]
        pid = segs[4] if len(segs) > 4 else None
        assert qs.get("supportsAllDrives") == "true", "every call must pass supportsAllDrives=true"
        if method == "DELETE":
            self.log_at_delete.append(Path(self.log_path).read_text() if self.log_path and Path(self.log_path).exists() else "")
            status = self.delete_status.get(pid, 204)
            return status, ({} if status in (204, 0) else {"error": {"errors": [{"reason": "forbidden"}], "message": SENT}})
        if method == "POST":
            if self.create_status == 0:
                return 0, {"error_text": SENT}
            return self.create_status, ({"id": "new"} if self.create_status == 200 else {"error": {"errors": [{"reason": "forbidden"}]}})
        if pid is not None:
            queue = self.get_replies.get(pid, [(404, {})])
            reply = queue.pop(0) if len(queue) > 1 else queue[0]
            return reply
        self.list_qs.append(qs)
        queue = self.perm_pages.get(segs[2], [(200, {"permissions": []})])
        status, reply = queue.pop(0) if len(queue) > 1 else queue[0]
        reply = dict(reply)
        if "nextPageToken" not in qs.get("fields", ""):
            reply.pop("nextPageToken", None)
        return status, reply


@pytest.fixture(autouse=True)
def record_fsync(monkeypatch):
    """Put fsync into the event order so a test can see it ran before the DELETE."""
    real = os.fsync
    holder = {}

    def spy(fd):
        if holder.get("api") is not None:
            holder["api"].events.append(("fsync",))
        return real(fd)

    monkeypatch.setattr(os, "fsync", spy)
    return holder


def run(module, monkeypatch, api, *argv, holder=None):
    if holder is not None:
        holder["api"] = api
    monkeypatch.setattr(module.common, "Auth", lambda args: api)
    monkeypatch.setattr(sys, "argv", [module.__name__ + ".py", *argv])
    with pytest.raises(SystemExit) as e:
        module.main()
    return e.value.code


def write_csv(tmp_path, rows):
    path = tmp_path / "audit.csv"
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=common.COLUMNS)
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in common.COLUMNS})
    return str(path)


def row(fid, pid="p1", link="anyone", inherited="no", inherited_from="", acted="u@example.com", role="reader", domain="",
        discover="false", name="Plan.doc"):
    return dict(file_id=fid, permission_id=pid, link_type=link, inherited=inherited, inherited_from=inherited_from,
                acted_as=acted, role=role, domain=domain, discoverable=discover, name=name, tenant="example.com")


def ids(tmp_path, *file_ids, text=None):
    p = tmp_path / "ids.txt"
    p.write_text(text if text is not None else "\n".join(file_ids) + "\n")
    return str(p)


def live_perm(ptype="anyone", role="reader", domain=None, discover=False):
    body = {"id": "p1", "type": ptype, "role": role, "allowFileDiscovery": discover}
    if domain:
        body["domain"] = domain
    return 200, body


def log_lines(path):
    return [json.loads(x) for x in Path(path).read_text().splitlines() if x.strip()]


# ---------------- fix.py ----------------
def test_dry_run_prints_the_plan_and_issues_no_call(monkeypatch, tmp_path, capsys):
    api = FakeApi()
    csv_path = write_csv(tmp_path, [row("F1", name="Passport.pdf")])
    code = run(fix, monkeypatch, api, "--csv", csv_path, "--ids-file", ids(tmp_path, "F1"))
    assert code == 0
    assert api.methods() == []  # no GET and no write
    out = capsys.readouterr().out
    assert "F1" in out and "p1" in out and "DRY RUN" in out
    assert list(tmp_path.glob("undo-*.jsonl")) == []


def test_skip_lines_for_inherited_unknown_and_no_sharer(monkeypatch, tmp_path, capsys):
    csv_path = write_csv(tmp_path, [row("F1", inherited="yes", inherited_from="PARENT"), row("F2", inherited="unknown"),
                                    row("F3", acted=""), row("F4", pid="p4")])
    code = run(fix, monkeypatch, FakeApi(), "--csv", csv_path, "--ids-file", ids(tmp_path, "F1", "F2", "F3", "F4"))
    out = capsys.readouterr().out
    assert code == 0
    assert "SKIP inherited from PARENT" in out and "SKIP inherited unknown" in out and "SKIP no sharer" in out
    assert out.count("PLAN delete") == 1 and "F4" in out.split("PLAN delete")[1]


def test_id_not_in_csv_is_a_usage_error_and_nothing_is_done(monkeypatch, tmp_path):
    api = FakeApi()
    csv_path = write_csv(tmp_path, [row("F1")])
    code = run(fix, monkeypatch, api, "--csv", csv_path, "--ids-file", ids(tmp_path, "F1", "MISSING"), "--apply")
    assert code == 2
    assert api.methods() == [] and list(tmp_path.glob("undo-*.jsonl")) == []


def test_blank_lines_in_ids_file_are_ignored(monkeypatch, tmp_path, capsys):
    csv_path = write_csv(tmp_path, [row("F1")])
    code = run(fix, monkeypatch, FakeApi(), "--csv", csv_path, "--ids-file", ids(tmp_path, text="\n  \nF1\n\n\t\n"))
    assert code == 0 and "PLAN delete" in capsys.readouterr().out


def test_apply_writes_and_fsyncs_the_intent_line_before_the_delete(monkeypatch, tmp_path, record_fsync, capsys):
    log = tmp_path / "my-undo.jsonl"
    api = FakeApi(log_path=log)
    api.get_replies["p1"] = [live_perm(role="writer", discover=True)]
    csv_path = write_csv(tmp_path, [row("F1", acted="owner@example.com", name="Passport.pdf")])
    code = run(fix, monkeypatch, api, "--csv", csv_path, "--ids-file", ids(tmp_path, "F1"), "--apply",
               "--undo-log", str(log), holder=record_fsync)
    assert code == 0
    kinds = [e[0] for e in api.events if e[0] in ("GET", "fsync", "DELETE")]
    assert kinds.index("fsync") < kinds.index("DELETE") and kinds.index("GET") < kinds.index("fsync")
    # the intent line was already on disk when DELETE ran
    assert len(api.log_at_delete) == 1
    intent = json.loads(api.log_at_delete[0].splitlines()[0])
    assert intent["event"] == "intent"
    assert (intent["file_id"], intent["permission_id"], intent["type"], intent["role"], intent["domain"]) == (
        "F1", "p1", "anyone", "writer", "")
    assert intent["allowFileDiscovery"] is True and intent["acted_as"] == "owner@example.com"
    out = capsys.readouterr().out
    assert "DELETED" in out


def test_apply_204_is_deleted_without_read_back_and_logs_a_result_line(monkeypatch, tmp_path):
    log = tmp_path / "u.jsonl"
    api = FakeApi(log_path=log)
    api.get_replies["p1"] = [live_perm()]
    csv_path = write_csv(tmp_path, [row("F1")])
    assert run(fix, monkeypatch, api, "--csv", csv_path, "--ids-file", ids(tmp_path, "F1"), "--apply", "--undo-log", str(log)) == 0
    gets_after_delete = [e for e in api.events[api.events.index(next(e for e in api.events if e[0] == "DELETE")):] if e[0] == "GET"]
    assert gets_after_delete == []
    lines = log_lines(log)
    assert [x["event"] for x in lines] == ["intent", "result"] and lines[1]["status"] == "DELETED"


def test_apply_uses_drive_scope_acted_as_and_supports_all_drives(monkeypatch, tmp_path):
    log = tmp_path / "u.jsonl"
    api = FakeApi(log_path=log)
    api.get_replies["p1"] = [live_perm()]
    csv_path = write_csv(tmp_path, [row("F1", acted="sharer@example.com")])
    run(fix, monkeypatch, api, "--csv", csv_path, "--ids-file", ids(tmp_path, "F1"), "--apply", "--undo-log", str(log))
    assert ("token", "sharer@example.com", ("drive",)) in api.events
    assert [e[2] for e in api.events if e[0] in ("GET", "DELETE")] == ["sharer@example.com", "sharer@example.com"]
    assert ("DELETE", "/files/F1/permissions/p1", "sharer@example.com", None) in api.events


def test_default_undo_log_sits_beside_the_csv(monkeypatch, tmp_path):
    api = FakeApi()
    api.get_replies["p1"] = [live_perm()]
    csv_path = write_csv(tmp_path, [row("F1")])
    run(fix, monkeypatch, api, "--csv", csv_path, "--ids-file", ids(tmp_path, "F1"), "--apply")
    logs = list(tmp_path.glob("undo-*.jsonl"))
    assert len(logs) == 1 and log_lines(logs[0])[0]["event"] == "intent"


def test_status_0_delete_reads_back_404_as_deleted(monkeypatch, tmp_path, capsys):
    log = tmp_path / "u.jsonl"
    api = FakeApi(log_path=log)
    api.delete_status["p1"] = 0
    api.get_replies["p1"] = [live_perm(), (404, {})]
    csv_path = write_csv(tmp_path, [row("F1")])
    code = run(fix, monkeypatch, api, "--csv", csv_path, "--ids-file", ids(tmp_path, "F1"), "--apply", "--undo-log", str(log))
    assert code == 0 and "DELETED" in capsys.readouterr().out
    assert [x["event"] for x in log_lines(log)] == ["intent", "result"]


def test_status_0_delete_with_permission_still_present_is_failed(monkeypatch, tmp_path, capsys):
    log = tmp_path / "u.jsonl"
    api = FakeApi(log_path=log)
    api.delete_status["p1"] = 0
    api.get_replies["p1"] = [live_perm(), live_perm()]
    csv_path = write_csv(tmp_path, [row("F1")])
    code = run(fix, monkeypatch, api, "--csv", csv_path, "--ids-file", ids(tmp_path, "F1"), "--apply", "--undo-log", str(log))
    assert code == 1 and "FAILED" in capsys.readouterr().out


def test_status_0_delete_unreadable_read_back_is_uncertain_with_intent_line(monkeypatch, tmp_path, capsys):
    log = tmp_path / "u.jsonl"
    api = FakeApi(log_path=log)
    api.delete_status["p1"] = 0
    api.get_replies["p1"] = [live_perm(), (0, {"error_text": SENT})]
    csv_path = write_csv(tmp_path, [row("F1")])
    code = run(fix, monkeypatch, api, "--csv", csv_path, "--ids-file", ids(tmp_path, "F1"), "--apply", "--undo-log", str(log))
    out = capsys.readouterr().out
    assert code == 1 and "UNCERTAIN" in out and SENT not in out
    lines = log_lines(log)
    assert lines[0]["event"] == "intent" and lines[-1]["status"] == "UNCERTAIN"


def test_delete_refused_is_failed_and_error_text_is_safe(monkeypatch, tmp_path, capsys):
    log = tmp_path / "u.jsonl"
    api = FakeApi(log_path=log)
    api.delete_status["p1"] = 403
    api.get_replies["p1"] = [live_perm()]
    csv_path = write_csv(tmp_path, [row("F1")])
    code = run(fix, monkeypatch, api, "--csv", csv_path, "--ids-file", ids(tmp_path, "F1"), "--apply", "--undo-log", str(log))
    out = capsys.readouterr().out
    assert code == 1 and "FAILED" in out and "HTTP 403" in out and SENT not in out


def test_permission_already_gone_is_skipped_without_delete(monkeypatch, tmp_path, capsys):
    api = FakeApi()
    api.get_replies["p1"] = [(404, {})]
    csv_path = write_csv(tmp_path, [row("F1")])
    code = run(fix, monkeypatch, api, "--csv", csv_path, "--ids-file", ids(tmp_path, "F1"), "--apply")
    assert code == 0 and "SKIP gone" in capsys.readouterr().out
    assert "DELETE" not in api.methods()
    assert list(tmp_path.glob("undo-*.jsonl")) == [] or log_lines(next(tmp_path.glob("undo-*.jsonl"))) == []


def test_permission_changed_type_is_skipped_without_delete(monkeypatch, tmp_path, capsys):
    api = FakeApi()
    api.get_replies["p1"] = [live_perm(ptype="user")]
    csv_path = write_csv(tmp_path, [row("F1")])
    code = run(fix, monkeypatch, api, "--csv", csv_path, "--ids-file", ids(tmp_path, "F1"), "--apply")
    assert code == 0 and "SKIP changed" in capsys.readouterr().out
    assert "DELETE" not in api.methods()


def test_permissions_get_names_its_fields(monkeypatch, tmp_path):
    seen = []
    api = FakeApi()
    api.get_replies["p1"] = [(404, {})]
    orig = api.call

    def spy(method, url, token, body=None):
        seen.append(url)
        return orig(method, url, token, body)

    api.call = spy
    csv_path = write_csv(tmp_path, [row("F1")])
    run(fix, monkeypatch, api, "--csv", csv_path, "--ids-file", ids(tmp_path, "F1"), "--apply")
    assert "fields=" in seen[0] and "allowFileDiscovery" in urllib.parse.unquote(seen[0])


def _spy(api):
    seen = []
    orig = api.call

    def spy(method, url, token, body=None):
        seen.append((method, url))
        return orig(method, url, token, body)

    api.call = spy
    return seen


def test_live_permission_inherited_everywhere_is_skipped_without_delete(monkeypatch, tmp_path, capsys):
    api = FakeApi()
    status, body = live_perm()
    body["permissionDetails"] = [{"inherited": True, "inheritedFrom": "PARENT"}]
    api.get_replies["p1"] = [(status, body)]
    seen = _spy(api)
    csv_path = write_csv(tmp_path, [row("F1")])
    code = run(fix, monkeypatch, api, "--csv", csv_path, "--ids-file", ids(tmp_path, "F1"), "--apply")
    assert code == 0 and "SKIP inherited now" in capsys.readouterr().out
    assert "DELETE" not in [m for m, _ in seen]
    assert "permissionDetails" in urllib.parse.unquote(seen[0][1])


def test_live_permission_with_any_direct_detail_is_deleted(monkeypatch, tmp_path, capsys):
    api = FakeApi()
    status, body = live_perm()
    body["permissionDetails"] = [{"inherited": True, "inheritedFrom": "PARENT"}, {"inherited": False}]
    api.get_replies["p1"] = [(status, body)]
    csv_path = write_csv(tmp_path, [row("F1")])
    code = run(fix, monkeypatch, api, "--csv", csv_path, "--ids-file", ids(tmp_path, "F1"), "--apply")
    assert code == 0 and "DELETED" in capsys.readouterr().out


def test_failed_token_for_a_row_is_failed_and_the_run_goes_on(monkeypatch, tmp_path, capsys):
    log = tmp_path / "u.jsonl"
    api = FakeApi(log_path=log)
    real = api.token

    def token(scopes, subject=None):
        if subject == "bad@example.com":
            raise RuntimeError(SENT)
        return real(scopes, subject)

    api.token = token
    api.get_replies["p2"] = [live_perm()]
    csv_path = write_csv(tmp_path, [row("F1", acted="bad@example.com"), row("F2", pid="p2")])
    code = run(fix, monkeypatch, api, "--csv", csv_path, "--ids-file", ids(tmp_path, "F1", "F2"), "--apply", "--undo-log", str(log))
    out = capsys.readouterr().out
    assert code == 1 and "FAILED" in out and "DELETED" in out and SENT not in out


# ---------------- undo.py ----------------
def intent(fid="F1", pid="p1", ptype="anyone", role="reader", domain="", discover=False, acted="owner@example.com"):
    return dict(event="intent", ts="2025-11-17T00:00:00Z", file_id=fid, permission_id=pid, type=ptype, role=role,
                domain=domain, allowFileDiscovery=discover, acted_as=acted)


def write_log(tmp_path, lines):
    p = tmp_path / "undo.jsonl"
    p.write_text("".join(json.dumps(x) + "\n" for x in lines))
    return str(p)


def posts(api):
    return [e for e in api.events if e[0] == "POST"]


def test_undo_dry_run_makes_no_call(monkeypatch, tmp_path, capsys):
    api = FakeApi()
    code = run(undo, monkeypatch, api, "--log", write_log(tmp_path, [intent()]))
    assert code == 0 and api.methods() == [] and "PLAN recreate" in capsys.readouterr().out


def test_undo_recreates_anyone_without_a_domain_and_domain_with_one(monkeypatch, tmp_path, capsys):
    api = FakeApi()
    log = write_log(tmp_path, [
        intent("F1", "pa", "anyone", "reader", "", False, "a@example.com"),
        intent("F2", "pd", "domain", "writer", "example.com", True, "b@example.com"),
    ])
    code = run(undo, monkeypatch, api, "--log", log, "--apply")
    assert code == 0
    by_file = {e[1]: e for e in posts(api)}
    assert by_file["/files/F1/permissions"][3] == {"type": "anyone", "role": "reader", "allowFileDiscovery": False}
    assert by_file["/files/F1/permissions"][2] == "a@example.com"
    assert by_file["/files/F2/permissions"][3] == {"type": "domain", "role": "writer", "domain": "example.com",
                                                   "allowFileDiscovery": True}
    assert by_file["/files/F2/permissions"][2] == "b@example.com"
    assert ("token", "a@example.com", ("drive",)) in api.events
    assert capsys.readouterr().out.count("RECREATED") == 2


def test_undo_reads_only_intent_lines(monkeypatch, tmp_path):
    api = FakeApi()
    log = write_log(tmp_path, [intent("F1"), dict(event="result", file_id="F1", permission_id="p1", status="DELETED",
                                                  type="domain", role="writer", domain="example.com", allowFileDiscovery=True,
                                                  acted_as="x@example.com"), intent("F2", "p2")])
    assert run(undo, monkeypatch, api, "--log", log, "--apply") == 0
    assert [e[1] for e in posts(api)] == ["/files/F1/permissions", "/files/F2/permissions"]


def test_undo_skips_a_permission_that_already_exists(monkeypatch, tmp_path, capsys):
    api = FakeApi()
    api.perm_pages["F1"] = [(200, {"permissions": [{"id": "z", "type": "anyone", "role": "reader"}]})]
    code = run(undo, monkeypatch, api, "--log", write_log(tmp_path, [intent("F1")]), "--apply")
    assert code == 0 and posts(api) == [] and "SKIP exists" in capsys.readouterr().out


def test_undo_existing_check_pages_and_names_its_fields(monkeypatch, tmp_path):
    api = FakeApi()
    api.perm_pages["F1"] = [(200, {"permissions": [{"id": "m", "type": "user"}], "nextPageToken": "n2"}),
                            (200, {"permissions": [{"id": "z", "type": "anyone", "role": "reader"}]})]
    run(undo, monkeypatch, api, "--log", write_log(tmp_path, [intent("F1")]), "--apply")
    assert posts(api) == []  # the match on page 2 was seen
    assert "nextPageToken" in api.list_qs[0]["fields"] and "permissions(" in api.list_qs[0]["fields"]


def test_undo_domain_link_for_another_domain_is_not_a_match(monkeypatch, tmp_path):
    api = FakeApi()
    api.perm_pages["F1"] = [(200, {"permissions": [{"id": "z", "type": "domain", "domain": "other.com", "role": "reader"}]})]
    run(undo, monkeypatch, api, "--log", write_log(tmp_path, [intent("F1", ptype="domain", domain="example.com")]), "--apply")
    assert len(posts(api)) == 1


def test_undo_200_is_recreated_without_read_back(monkeypatch, tmp_path):
    api = FakeApi()
    run(undo, monkeypatch, api, "--log", write_log(tmp_path, [intent("F1")]), "--apply")
    after_post = api.events[api.events.index(posts(api)[0]):]
    assert [e for e in after_post if e[0] == "GET"] == []


def test_undo_status_0_reads_back(monkeypatch, tmp_path, capsys):
    cases = [
        ([(200, {"permissions": []}), (200, {"permissions": [{"id": "n", "type": "anyone", "role": "reader"}]})], 0, "RECREATED"),
        ([(200, {"permissions": []}), (200, {"permissions": []})], 1, "FAILED"),
        ([(200, {"permissions": []}), (0, {"error_text": SENT})], 1, "UNCERTAIN"),
    ]
    for pages, want_code, word in cases:
        api = FakeApi()
        api.create_status = 0
        api.perm_pages["F1"] = list(pages)
        code = run(undo, monkeypatch, api, "--log", write_log(tmp_path, [intent("F1")]), "--apply")
        out = capsys.readouterr().out
        assert code == want_code and word in out and SENT not in out, word


def test_undo_create_refused_is_failed(monkeypatch, tmp_path, capsys):
    api = FakeApi()
    api.create_status = 403
    code = run(undo, monkeypatch, api, "--log", write_log(tmp_path, [intent("F1")]), "--apply")
    out = capsys.readouterr().out
    assert code == 1 and "FAILED" in out and "HTTP 403" in out


def test_undo_file_id_filter(monkeypatch, tmp_path):
    api = FakeApi()
    run(undo, monkeypatch, api, "--log", write_log(tmp_path, [intent("F1"), intent("F2", "p2")]), "--file-id", "F2", "--apply")
    assert [e[1] for e in posts(api)] == ["/files/F2/permissions"]


def test_undo_unreadable_log_line_is_a_usage_error(monkeypatch, tmp_path):
    api = FakeApi()
    p = tmp_path / "undo.jsonl"
    p.write_text(json.dumps(intent("F1")) + "\n{not json\n")
    assert run(undo, monkeypatch, api, "--log", str(p), "--apply") == 2
    assert api.methods() == []


def test_undo_missing_log_is_a_usage_error(monkeypatch, tmp_path):
    assert run(undo, monkeypatch, FakeApi(), "--log", str(tmp_path / "nope.jsonl")) == 2


def _domain_perm(details=None):
    p = {"id": "z", "type": "domain", "domain": "example.com", "role": "reader"}
    if details is not None:
        p["permissionDetails"] = details
    return p


def _writer_log(tmp_path):
    return write_log(tmp_path, [intent("F", ptype="domain", role="writer", domain="example.com", acted="u@example.com")])


def test_undo_inherited_only_grant_does_not_count_as_existing(monkeypatch, tmp_path, capsys):
    # shared-drive file: the direct writer grant was deleted, an inherited reader grant of the same domain remains
    api = FakeApi()
    api.perm_pages["F"] = [(200, {"permissions": [_domain_perm([{"inherited": True, "inheritedFrom": "DRIVE"}])]})]
    code = run(undo, monkeypatch, api, "--log", _writer_log(tmp_path), "--apply")
    out = capsys.readouterr().out
    assert "SKIP exists" not in out and "RECREATED" in out and code == 0
    assert len(posts(api)) == 1
    assert posts(api)[0][3]["type"] == "domain" and posts(api)[0][3]["role"] == "writer"
    assert posts(api)[0][3]["domain"] == "example.com"
    assert "permissionDetails" in urllib.parse.unquote(api.list_qs[0]["fields"])


@pytest.mark.parametrize("details", [None, [{"inherited": False}],
                                     [{"inherited": True, "inheritedFrom": "D"}, {"inherited": False}]])
def test_undo_direct_grant_counts_as_existing(monkeypatch, tmp_path, capsys, details):
    api = FakeApi()
    api.perm_pages["F"] = [(200, {"permissions": [_domain_perm(details)]})]
    code = run(undo, monkeypatch, api, "--log", _writer_log(tmp_path), "--apply")
    assert code == 0 and posts(api) == [] and "SKIP exists" in capsys.readouterr().out


def test_undo_status_0_read_back_ignores_an_inherited_leftover(monkeypatch, tmp_path, capsys):
    api = FakeApi()
    api.create_status = 0
    inh = (200, {"permissions": [_domain_perm([{"inherited": True, "inheritedFrom": "D"}])]})
    api.perm_pages["F"] = [inh, inh]
    code = run(undo, monkeypatch, api, "--log", _writer_log(tmp_path), "--apply")
    out = capsys.readouterr().out
    assert code == 1 and "FAILED" in out and "RECREATED" not in out
