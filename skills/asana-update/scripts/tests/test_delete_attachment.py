"""delete_attachment.py: back up named files, then delete. No network; request is faked."""
import io
import sys
import urllib.error
import urllib.request
from pathlib import Path

import pytest

import delete_attachment as da

TASK = "1210000000000003"
URL = f"https://app.asana.com/0/0/{TASK}/f"
TOKEN = "TEST-ASANA-TOKEN"
FIELDS = "name,size,parent.gid,download_url"


def attachment(gid, name, parent=TASK):
    return {"gid": gid, "name": name, "size": 3, "parent": {"gid": parent},
            "download_url": f"https://storage.example/{gid}?signed=yes"}


class FakeAsana:
    """Records calls; a delete can stick, fail, or land with its reply lost."""

    def __init__(self, rows=None, delete_sticks=True, delete_fails=False,
                 read_back_error=None, read_error_gid=None, stale_reads=0):
        if rows is None:
            rows = [attachment("1", "TN1.jpg"), attachment("2", "TN2.jpg")]
        self.attachments = {row["gid"]: row for row in rows}
        self.delete_sticks = delete_sticks
        self.delete_fails = delete_fails
        self.read_back_error = read_back_error
        self.read_error_gid = read_error_gid
        self.calls = []
        self.stale_reads = stale_reads
        self.stale = {}
        self.sleeps = []

    def __call__(self, method, path, token, data=None, params=None):
        assert token == TOKEN
        self.calls.append((method, path, data, dict(params or {})))
        gid = path.rsplit("/", 1)[1]
        assert path == f"/attachments/{gid}"
        if method == "DELETE":
            if self.delete_fails == "lost":
                self.attachments.pop(gid)
                raise TimeoutError("reply lost")
            if self.delete_fails:
                raise RuntimeError("DELETE denied")
            if self.delete_sticks:
                row = self.attachments.pop(gid)
                if self.stale_reads:
                    self.stale[gid] = [self.stale_reads, row]
            return {"data": {}}
        assert method == "GET"
        if params == {"opt_fields": "name"}:
            if self.read_back_error:
                raise self.read_back_error
            if self.stale.get(gid, [0])[0] > 0:
                self.stale[gid][0] -= 1
                return {"data": self.stale[gid][1]}
        else:
            assert params == {"opt_fields": FIELDS}
            if gid == self.read_error_gid:
                raise RuntimeError("attachment read failed")
        if gid not in self.attachments:
            raise urllib.error.HTTPError(path, 404, "Not Found", {}, None)
        return {"data": self.attachments[gid]}

    def writes(self):
        return [c for c in self.calls if c[0] != "GET"]


@pytest.fixture
def run(monkeypatch, capsys, tmp_path):
    def _run(fake, extra=(), task=TASK, pairs=None, fail_download=False, payload=b"abc"):
        tokens, downloads = [], []
        backup = tmp_path / "nested" / "backup"

        def download(url, path):
            downloads.append((url, Path(path)))
            assert TOKEN not in str((url, path))
            assert fake.writes() == []
            assert [c[1] for c in fake.calls] == ["/attachments/1", "/attachments/2"]
            if fail_download and len(downloads) == 2:
                raise OSError("download failed")
            Path(path).write_bytes(payload)

        monkeypatch.setattr(da, "fetch_token", lambda **k: tokens.append(k) or TOKEN)
        monkeypatch.setattr(da, "request", fake)
        monkeypatch.setattr(da, "download", download)
        monkeypatch.setattr(da, "sleep", fake.sleeps.append)
        if pairs is None:
            pairs = ["--attachment", "1", "--expect-name", "TN1.jpg",
                     "--attachment", "2", "--expect-name", "TN2.jpg"]
        code = 0
        try:
            da.main([task, *pairs, "--backup-dir", str(backup), *extra])
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
            if isinstance(exc.code, str):
                print(exc.code, file=sys.stderr)
        out = capsys.readouterr()
        return out.out, out.err, code, downloads, tokens, backup
    return _run


def test_happy_path_backs_up_every_file_before_deleting(run):
    fake = FakeAsana()
    out, _, code, downloads, tokens, backup = run(fake, task=URL)
    assert code == 0
    assert tokens == [{}]
    assert downloads == [(f"https://storage.example/{gid}?signed=yes", backup / f"{gid}-TN{gid}.jpg")
                         for gid in ("1", "2")]
    for gid in ("1", "2"):
        path = backup / f"{gid}-TN{gid}.jpg"
        assert path.read_bytes() == b"abc"
        assert f"{gid} TN{gid}.jpg 3 bytes on task {TASK}" in out
        assert f"BACKED UP {gid} {path}" in out
        assert f"DELETED {gid} TN{gid}.jpg" in out
    assert out.index("BACKED UP 2") < out.index("DELETED 1")
    assert out.strip().endswith(URL)
    assert [(c[0], c[1], c[3]) for c in fake.calls] == [
        ("GET", "/attachments/1", {"opt_fields": FIELDS}),
        ("GET", "/attachments/2", {"opt_fields": FIELDS}),
        ("DELETE", "/attachments/1", {}),
        ("GET", "/attachments/1", {"opt_fields": "name"}),
        ("DELETE", "/attachments/2", {}),
        ("GET", "/attachments/2", {"opt_fields": "name"}),
    ]


def test_wrong_parent_on_second_file_refuses_everything(run):
    fake = FakeAsana([attachment("1", "TN1.jpg"), attachment("2", "TN2.jpg", parent="999")])
    _, err, code, downloads, _, _ = run(fake)
    assert code == 2 and downloads == [] and fake.writes() == []
    assert "2" in err and "parent" in err and TASK in err and "999" in err


def test_name_mismatch_refuses_everything(run):
    fake = FakeAsana([attachment("1", "tn1.jpg"), attachment("2", "TN2.jpg")])
    _, err, code, downloads, _, _ = run(fake)
    assert code == 2 and downloads == [] and fake.writes() == []
    assert "1" in err and "name" in err and "TN1.jpg" in err and "tn1.jpg" in err


def test_count_mismatch_makes_no_request(run):
    fake = FakeAsana()
    _, err, code, downloads, tokens, _ = run(fake, pairs=["--attachment", "1"])
    assert code == 2 and fake.calls == [] and downloads == [] and tokens == []
    assert "refusing to delete: give one --expect-name per --attachment" in err


def test_dry_run_only_reads(run):
    fake = FakeAsana()
    out, _, code, downloads, _, backup = run(fake, extra=["--dry-run"])
    assert code == 0 and downloads == [] and not backup.exists()
    assert "DRY RUN - nothing downloaded or deleted" in out
    assert [(c[0], c[1]) for c in fake.calls] == [
        ("GET", "/attachments/1"), ("GET", "/attachments/2")]


def test_download_failure_prevents_every_delete(run):
    fake = FakeAsana()
    _, err, code, downloads, _, _ = run(fake, fail_download=True)
    assert code == 2 and fake.writes() == []
    assert len(downloads) == 2 and "2" in err and "download failed" in err


def test_wrong_saved_size_prevents_every_delete(run):
    fake = FakeAsana()
    _, err, code, _, _, _ = run(fake, payload=b"short")
    assert code == 2 and fake.writes() == []
    assert "1" in err and "size" in err and "3" in err and "5" in err


@pytest.mark.parametrize("size", [None, "3", True])
def test_missing_size_refuses_before_any_download(run, size):
    fake = FakeAsana()
    row = fake.attachments["2"]
    if size is None:
        del row["size"]
    else:
        row["size"] = size
    _, err, code, downloads, _, _ = run(fake)
    assert code == 2 and downloads == [] and fake.writes() == []
    assert "attachment 2 has no size from Asana" in err


def test_delete_reply_lost_but_landed_is_deleted(run):
    fake = FakeAsana(delete_fails="lost")
    out, _, code, _, _, _ = run(fake)
    assert code == 0 and "DELETED 1 TN1.jpg" in out and "DELETED 2 TN2.jpg" in out
    assert fake.attachments == {}


@pytest.mark.parametrize("delete_fails", [False, True])
def test_delete_did_not_stick_stops(run, delete_fails):
    fake = FakeAsana(delete_sticks=False, delete_fails=delete_fails)
    out, err, code, _, _, _ = run(fake)
    assert code == 1 and "FAILED 1 TN1.jpg" in out and "NOT TRIED 2 TN2.jpg" in out
    assert [c[1] for c in fake.writes()] == ["/attachments/1"]
    assert "DELETE" in err and ("raised" if delete_fails else "did not raise") in err
    if delete_fails:
        assert "DELETE denied" in err
    assert out.strip().endswith(URL)


@pytest.mark.parametrize("error", [RuntimeError("read-back failed"),
                                    urllib.error.HTTPError("url", 403, "Forbidden", {}, None)])
def test_read_back_error_is_uncertain_and_stops(run, error):
    fake = FakeAsana(read_back_error=error)
    out, err, code, _, _, _ = run(fake)
    assert code == 1 and "UNCERTAIN 1 TN1.jpg" in out and "NOT TRIED 2 TN2.jpg" in out
    assert "read the task's attachments before you run this again" in err
    assert [c[1] for c in fake.writes()] == ["/attachments/1"]
    assert out.strip().endswith(URL)


def test_download_uses_plain_url_without_authorization(monkeypatch, tmp_path):
    calls = []

    def urlopen(url, timeout):
        calls.append((url, timeout))
        return io.BytesIO(b"file bytes")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    url = "https://storage.example/file?signed=yes"
    path = tmp_path / "backup.jpg"
    da.download(url, path)
    assert calls == [(url, 60)]
    assert TOKEN not in str(calls)
    assert path.read_bytes() == b"file bytes"


def test_initial_read_error_refuses_everything(run):
    fake = FakeAsana(read_error_gid="2")
    _, err, code, downloads, _, _ = run(fake)
    assert code == 2 and downloads == [] and fake.writes() == []
    assert "2" in err and "attachment read failed" in err


def test_missing_download_url_prevents_every_delete(run):
    fake = FakeAsana()
    fake.attachments["2"].pop("download_url")
    _, err, code, _, _, _ = run(fake)
    assert code == 2 and fake.writes() == []
    assert "2" in err and "download_url" in err


@pytest.mark.parametrize("task,pairs", [
    ("not-a-task", None),
    (TASK, ["--attachment", "bad-gid", "--expect-name", "TN1.jpg"]),
])
def test_invalid_gid_refuses_before_requests(run, task, pairs):
    fake = FakeAsana()
    _, err, code, downloads, tokens, _ = run(fake, task=task, pairs=pairs)
    assert code == 2 and fake.calls == [] and downloads == [] and tokens == []
    assert "refusing to delete:" in err


def test_token_options_are_forwarded(run):
    fake = FakeAsana()
    _, _, code, _, tokens, _ = run(fake, extra=[
        "--token-secret", "other-pat", "--token-project", "other-project", "--dry-run"])
    assert code == 0 and tokens == [{"secret_name": "other-pat", "project": "other-project"}]


def test_stale_read_back_waits_then_reports_deleted(run):
    fake = FakeAsana(stale_reads=2)
    out, _, code, _, _, _ = run(fake)
    assert code == 0 and "DELETED 1 TN1.jpg" in out and "DELETED 2 TN2.jpg" in out
    assert "FAILED" not in out
    assert fake.sleeps == [1, 2, 1, 2]


def test_file_still_there_after_every_read_back_fails(run):
    fake = FakeAsana(delete_sticks=False)
    out, _, code, _, _, _ = run(fake)
    assert code == 1 and "FAILED 1 TN1.jpg" in out and "NOT TRIED 2 TN2.jpg" in out
    assert fake.sleeps == [1, 2, 3]
    reads = [c for c in fake.calls if c[0] == "GET" and c[3] == {"opt_fields": "name"}]
    assert len(reads) == 4

