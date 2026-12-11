"""edit_time_entry.py: edit a time entry in place. No network; request is faked."""
import sys

import pytest

import edit_time_entry as ete

ENTRY = "1211111111111111"
TASK = "1210000000000003"
ME = {"gid": "900", "name": "Mark"}
OTHER = {"gid": "111", "name": "Sam"}


def entry(minutes=30, on="2026-11-11", creator=ME):
    return {"gid": ENTRY, "duration_minutes": minutes, "entered_on": on,
            "created_by": creator, "task": {"gid": TASK, "name": "Fix thing"}}


class FakeAsana:
    def __init__(self, row=None, put_sticks=True, read_back_fails=False, put_fails=False,
                 rows=None, page_size=100):
        self.row = row or entry()
        self.put_sticks = put_sticks
        self.read_back_fails = read_back_fails
        self.put_fails = put_fails
        self.rows = rows
        self.page_size = page_size
        self.calls = []
        self.puts = 0

    def __call__(self, method, path, token, data=None, params=None):
        self.calls.append((method, path, data, dict(params or {})))
        assert method != "DELETE"
        if path == "/users/me":
            return {"data": ME}
        if path == f"/tasks/{TASK}/time_tracking_entries":
            start = int((params or {}).get("offset") or 0)
            page = self.rows[start:start + self.page_size]
            nxt = start + self.page_size
            more = {"offset": str(nxt)} if nxt < len(self.rows) else None
            return {"data": page, "next_page": more}
        assert path == f"/time_tracking_entries/{ENTRY}"
        if method == "PUT":
            if self.put_fails:
                raise RuntimeError("HTTP 403 PUT")
            if self.put_sticks:
                self.row = {**self.row, **data["data"]}
            return {"data": self.row}
        if self.puts_done() and self.read_back_fails:
            raise RuntimeError("read-back boom")
        return {"data": self.row}

    def puts_done(self):
        return any(c[0] == "PUT" for c in self.calls)

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]


@pytest.fixture
def run(monkeypatch, capsys):
    def _run(fake, argv):
        tokens = []
        monkeypatch.setattr(ete, "fetch_token", lambda **k: tokens.append(k) or "TOK")
        monkeypatch.setattr(ete, "request", fake)
        code = 0
        try:
            ete.main(argv)
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
            if isinstance(exc.code, str):
                print(exc.code, file=sys.stderr)
        out = capsys.readouterr()
        return out.out, out.err, code, tokens
    return _run


def test_redate_only(run):
    fake = FakeAsana()
    out, _, code, tokens = run(fake, [ENTRY, "--date", "2026-11-10"])
    assert code == 0 and "OK" in out
    assert tokens == [{"personal": True}]  # the personal PAT, never the service token
    assert fake.writes() == [("PUT", f"/time_tracking_entries/{ENTRY}",
                              {"data": {"entered_on": "2026-11-10"}}, {})]
    assert f"https://app.asana.com/0/0/{TASK}/f" in out
    assert "2026-11-11 -> 2026-11-10" in out and "Fix thing" in out


def test_minutes_only(run):
    fake = FakeAsana()
    out, _, code, _ = run(fake, [ENTRY, "--minutes", "45"])
    assert code == 0 and "OK" in out
    assert fake.writes()[0][2] == {"data": {"duration_minutes": 45}}


def test_both(run):
    fake = FakeAsana()
    out, _, code, _ = run(fake, [ENTRY, "--minutes", "45", "--date", "2026-11-10"])
    assert code == 0 and "OK" in out
    assert fake.writes()[0][2] == {"data": {"duration_minutes": 45, "entered_on": "2026-11-10"}}
    assert fake.row["duration_minutes"] == 45 and fake.row["entered_on"] == "2026-11-10"


def test_unchanged_writes_nothing(run):
    fake = FakeAsana()
    out, _, code, _ = run(fake, [ENTRY, "--minutes", "30", "--date", "2026-11-11"])
    assert code == 0 and "UNCHANGED" in out
    assert fake.writes() == []


def test_dry_run_writes_nothing(run):
    fake = FakeAsana()
    out, _, code, _ = run(fake, [ENTRY, "--date", "2026-11-10", "--dry-run"])
    assert code == 0 and "DRY RUN" in out and '"entered_on": "2026-11-10"' in out
    assert fake.writes() == []
    assert fake.calls[0][1] == f"/time_tracking_entries/{ENTRY}"  # entry read first


def test_wrong_creator_refused_without_put(run):
    fake = FakeAsana(row=entry(creator=OTHER))
    out, err, code, _ = run(fake, [ENTRY, "--date", "2026-11-10"])
    assert code == 2 and "Sam" in err and "Mark" in err
    assert "OK" not in out
    assert fake.writes() == []


def test_wrong_creator_refused_on_dry_run_too(run):
    fake = FakeAsana(row=entry(creator=OTHER))
    _, _, code, _ = run(fake, [ENTRY, "--minutes", "5", "--dry-run"])
    assert code == 2


def test_read_back_mismatch_is_failed(run):
    fake = FakeAsana(put_sticks=False)
    out, _, code, _ = run(fake, [ENTRY, "--date", "2026-11-10"])
    assert code == 1 and "FAILED" in out and "OK" not in out


def test_read_back_error_is_uncertain(run):
    fake = FakeAsana(read_back_fails=True)
    out, err, code, _ = run(fake, [ENTRY, "--date", "2026-11-10"])
    assert code == 1 and "UNCERTAIN" in out
    assert "before you run this again" in err


def test_put_error_is_failed(run):
    fake = FakeAsana(put_fails=True)
    out, _, code, _ = run(fake, [ENTRY, "--minutes", "5"])
    assert code == 1 and "FAILED" in out


@pytest.mark.parametrize("argv", [
    [ENTRY, "--date", "2026-13-40"],
    [ENTRY, "--date", "11/10/2026"],
    [ENTRY, "--date", "26-11-10"],
    [ENTRY, "--minutes", "0"],
    [ENTRY, "--minutes", "1441"],
    [ENTRY, "--minutes", "abc"],
    [ENTRY],                       # nothing to change
    ["abc", "--minutes", "5"],     # not a gid
])
def test_bad_input_refused_before_any_call(run, argv):
    fake = FakeAsana()
    _, _, code, tokens = run(fake, argv)
    assert code == 2
    assert fake.calls == [] and tokens == []


def test_list_paginates_and_filters(run):
    rows = [entry(10, "2026-11-10"), entry(20, "2026-11-11"), entry(30, "2026-11-10")]
    for i, r in enumerate(rows):
        r["gid"] = str(100 + i)
    fake = FakeAsana(rows=rows, page_size=2)
    out, _, code, _ = run(fake, ["--task", f"https://app.asana.com/0/0/{TASK}/f", "--list"])
    assert code == 0 and "100" in out and "101" in out and "102" in out and "3 entries" in out
    reads = [c for c in fake.calls if c[1] == f"/tasks/{TASK}/time_tracking_entries"]
    assert len(reads) == 2 and reads[1][3]["offset"] == "2"
    assert fake.writes() == []

    fake = FakeAsana(rows=rows, page_size=2)
    out, _, code, _ = run(fake, ["--task", TASK, "--list", "--date", "2026-11-10"])
    assert "100" in out and "102" in out and "101" not in out and "2 entries" in out


def test_list_needs_task_and_refuses_edit_flags(run):
    assert run(FakeAsana(rows=[]), ["--list"])[2] == 2
    assert run(FakeAsana(rows=[]), ["--task", TASK, "--list", "--minutes", "5"])[2] == 2


def test_no_delete_in_source():
    from pathlib import Path
    text = Path(ete.__file__).read_text(encoding="utf-8")
    assert "DELETE" not in text
