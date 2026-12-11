"""download_attachments.py: read-only attachment download. No network; request and download are faked."""
import errno
import io
import stat
import urllib.error
import urllib.request
from pathlib import Path

import pytest

import _asana
import download_attachments as dl

TASK = "1210000000000004"
URL = f"https://app.asana.com/0/0/{TASK}/f"
TOKEN = "TEST-ASANA-TOKEN"


def att(gid, name, size=3, url="auto", host="asana", created="2026-11-01T00:00:00.000Z", **extra):
    if url == "auto":
        url = f"https://storage.example/{gid}?signature=SECRETSIG"
    row = {"gid": gid, "name": name, "size": size, "download_url": url, "host": host,
           "created_at": created, "resource_subtype": "asana"}
    row.update(extra)
    return row


class FakeAsana:
    """Serves the attachment list in pages of `page` rows; records every call."""

    def __init__(self, rows, page=100, error=None):
        self.rows, self.page, self.error, self.calls = rows, page, error, []

    def __call__(self, method, path, token, data=None, params=None):
        assert token == TOKEN
        self.calls.append((method, path, dict(params or {})))
        if self.error:
            raise self.error
        assert method == "GET" and path == f"/tasks/{TASK}/attachments"
        start = int((params or {}).get("offset") or 0)
        chunk = self.rows[start:start + self.page]
        nxt = start + self.page
        resp = {"data": chunk}
        if nxt < len(self.rows):
            resp["next_page"] = {"offset": str(nxt)}
        return resp


@pytest.fixture
def run(monkeypatch, capsys, tmp_path):
    def _run(rows=None, argv_extra=(), out=None, fake=None, payload=b"abc", fail_gids=(),
             task=URL, token_error=None):
        fake = fake or FakeAsana(rows if rows is not None else [])
        downloads = []

        def download(url, path):
            downloads.append((url, Path(path)))
            assert TOKEN not in url and TOKEN not in str(path)
            if any(f"/{g}?" in url for g in fail_gids):
                raise OSError("disk exploded")
            data = payload(url) if callable(payload) else payload
            with open(path, "xb") as fh:  # like the real one: never overwrites
                fh.write(data)
            return len(data)

        def fetch(**kwargs):
            _run.fetch_kwargs.append(kwargs)
            if token_error:
                raise token_error
            return TOKEN

        monkeypatch.setattr(dl, "fetch_token", fetch)
        monkeypatch.setattr(dl, "request", fake)
        monkeypatch.setattr(dl, "download", download)
        out_dir = out if out is not None else tmp_path / "saved"
        code = 0
        try:
            dl.main([task, "--out", str(out_dir), *argv_extra])
        except SystemExit as exc:
            code = exc.code if isinstance(exc.code, int) else 1
        cap = capsys.readouterr()
        return cap.out, cap.err, code, downloads, fake, Path(out_dir)
    _run.fetch_kwargs = []
    return _run


def test_lists_fields_and_saves_each_file(run):
    out, err, code, downloads, fake, folder = run([att("11", "plan.jpg", size=5)], payload=b"12345")
    assert code == 0
    assert "11 | 2026-11-01T00:00:00.000Z | plan.jpg | 5 | asana" in out
    assert f"SAVED {folder / '11_plan.jpg'} 5 bytes" in out
    assert (folder / "11_plan.jpg").read_bytes() == b"12345"
    assert "DONE saved=1" in out and "failed=0" in out
    assert err == ""
    assert downloads == [("https://storage.example/11?signature=SECRETSIG", folder / "11_plan.jpg.part")]
    assert not list(folder.glob("*.part"))


def test_request_is_get_only_and_asks_for_the_spec_fields(run):
    *_, fake, _ = run([att("11", "a.txt")])
    method, path, params = fake.calls[0]
    assert (method, path) == ("GET", f"/tasks/{TASK}/attachments")
    for field in ("name", "size", "download_url", "host", "created_at", "resource_subtype"):
        assert field in params["opt_fields"].split(",")
    assert all(c[0] == "GET" for c in fake.calls)


def test_follows_pagination(run):
    rows = [att(str(g), f"f{g}.txt") for g in (21, 22, 23)]
    out, _, code, downloads, fake, folder = run(fake=FakeAsana(rows, page=2))
    assert code == 0 and len(downloads) == 3
    assert [c[2].get("offset") for c in fake.calls] == [None, "2"]
    for g in (21, 22, 23):
        assert (folder / f"{g}_f{g}.txt").exists()
    assert "saved=3" in out


def test_skips_an_existing_file_and_never_overwrites(run, tmp_path):
    folder = tmp_path / "saved"
    folder.mkdir()
    (folder / "31_keep.txt").write_bytes(b"MINE")
    out, _, code, downloads, _, _ = run([att("31", "keep.txt"), att("32", "new.txt")], out=folder)
    assert code == 0
    assert f"SKIP {folder / '31_keep.txt'}" in out
    assert (folder / "31_keep.txt").read_bytes() == b"MINE"
    assert [d[1].name for d in downloads] == ["32_new.txt.part"]
    assert "skipped=1" in out


def test_skip_when_the_file_appears_during_the_download(run, tmp_path, monkeypatch):
    folder = tmp_path / "saved"
    real = dl.place

    def racing(part, dest):
        Path(dest).write_bytes(b"RACER")
        return real(part, dest)

    monkeypatch.setattr(dl, "place", racing)
    out, _, code, _, _, _ = run([att("33", "r.txt")], out=folder)
    assert code == 0 and "SKIP" in out
    assert (folder / "33_r.txt").read_bytes() == b"RACER"
    assert not list(folder.glob("*.part"))


def test_link_only_when_no_download_url(run):
    rows = [att("41", "Shared doc", size=None, url=None, host="external",
                view_url="https://docs.example/x")]
    out, _, code, downloads, _, folder = run(rows)
    assert code == 0 and downloads == []
    assert "LINK-ONLY 41 Shared doc https://docs.example/x" in out
    assert "link-only=1" in out
    assert not list(folder.iterdir())


def test_link_only_falls_back_to_the_task_link(run):
    out, _, _, downloads, _, _ = run([att("42", "Doc", url=None, host="external")])
    assert downloads == [] and f"LINK-ONLY 42 Doc https://app.asana.com/0/0/{TASK}/f" in out


@pytest.mark.parametrize("name", ["../../etc/passwd", "a/b.txt", "..", "a\\b..c", "x\x1b[31my.txt", "", "///"])
def test_unsafe_names_stay_inside_out(run, name):
    out, _, code, downloads, _, folder = run([att("51", name)])
    assert code == 0
    saved = [p for p in folder.rglob("*") if p.is_file()]
    assert len(saved) == 1
    assert saved[0].parent == folder
    assert saved[0].name.startswith("51_")
    assert "/" not in saved[0].name and ".." not in saved[0].name
    assert "\x1b" not in out and "\x1b" not in saved[0].name


def test_safe_name_cases():
    assert dl.safe_name("../x") == "__x"
    assert dl.safe_name("..") == "attachment"
    assert dl.safe_name(None) == "attachment"
    assert dl.safe_name("a b.pdf") == "a b.pdf"
    assert len(dl.safe_name("n" * 500)) == dl.MAX_NAME_BYTES
    cjk = dl.safe_name("\u6f22" * 200)  # 3 bytes each: cut on bytes, never inside a character
    assert len(cjk.encode()) <= dl.MAX_NAME_BYTES and cjk == "\u6f22" * (dl.MAX_NAME_BYTES // 3)
    assert dl.safe_name("\ud800x") == "?x"  # a lone surrogate from JSON must not crash


def test_dry_run_downloads_nothing_and_creates_nothing(run, tmp_path):
    folder = tmp_path / "never"
    out, _, code, downloads, _, _ = run([att("61", "a.txt"), att("62", "b.txt", url=None)],
                                        ["--dry-run"], out=folder)
    assert code == 0 and downloads == []
    assert not folder.exists()
    assert "61 | " in out and f"DRY-RUN {folder / '61_a.txt'}" in out and "LINK-ONLY 62" in out
    assert "dry run" in out


def test_refuses_out_inside_a_git_work_tree(run, tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    out, err, code, downloads, fake, _ = run([att("71", "a.txt")], out=repo / "files" / "x")
    assert code == 2 and downloads == [] and fake.calls == []
    assert "git work tree" in err
    assert not (repo / "files").exists()


def test_refuses_out_inside_a_linked_worktree(run, tmp_path):
    repo = tmp_path / "wt"
    repo.mkdir()
    (repo / ".git").write_text("gitdir: /elsewhere/.git/worktrees/wt\n")
    _, err, code, downloads, _, _ = run([att("72", "a.txt")], out=repo / "files")
    assert code == 2 and downloads == [] and "git work tree" in err


def test_allow_git_dir_passes(run, tmp_path):
    repo = tmp_path / "repo2"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    _, _, code, downloads, _, folder = run([att("73", "a.txt")], ["--allow-git-dir"], out=repo / "files")
    assert code == 0 and len(downloads) == 1 and (folder / "73_a.txt").exists()


def test_an_empty_stray_dot_git_folder_is_not_a_work_tree(run, tmp_path):
    (tmp_path / "stray" / ".git").mkdir(parents=True)  # like /tmp/.git on the Claude VM
    _, _, code, downloads, _, _ = run([att("74", "a.txt")], out=tmp_path / "stray" / "files")
    assert code == 0 and len(downloads) == 1


def test_size_mismatch_warns_and_keeps_the_file(run):
    out, err, code, _, _, folder = run([att("81", "a.txt", size=99)], payload=b"abc")
    assert code == 0
    assert "WARN 81 size mismatch" in err and "99" in err and "3" in err
    assert (folder / "81_a.txt").read_bytes() == b"abc"
    assert "SAVED" in out


def test_no_size_from_asana_means_no_warning(run):
    _, err, code, *_ = run([att("82", "a.txt", size=None)])
    assert code == 0 and err == ""


def test_a_failed_download_exits_1_and_the_others_still_run(run):
    rows = [att("91", "a.txt"), att("92", "b.txt"), att("93", "c.txt")]
    out, _, code, downloads, _, folder = run(rows, fail_gids=("92",))
    assert code == 1
    assert "FAILED 92 b.txt OSError" in out
    assert (folder / "91_a.txt").exists() and (folder / "93_c.txt").exists()
    assert not (folder / "92_b.txt").exists() and not list(folder.glob("*.part"))
    assert "saved=2" in out and "failed=1" in out


def test_non_https_download_url_is_not_fetched(run):
    out, _, code, downloads, _, _ = run([att("94", "a.txt", url="file:///etc/passwd")])
    assert code == 1 and downloads == []
    assert "FAILED 94 a.txt" in out and "not https" in out


def test_name_filter_is_a_case_insensitive_substring(run):
    rows = [att("101", "ATO plan letter.jpg"), att("102", "other.png")]
    out, _, code, downloads, _, folder = run(rows, ["--name-filter", "ato PLAN"])
    assert code == 0 and len(downloads) == 1
    assert (folder / "101_ATO plan letter.jpg").exists() and not (folder / "102_other.png").exists()
    assert "102 |" not in out


def test_nothing_to_download_exits_0(run):
    out, _, code, downloads, _, _ = run([])
    assert code == 0 and downloads == [] and "no matching attachments" in out


def test_out_is_created_with_mode_0700(run, tmp_path):
    _, _, code, _, _, folder = run([att("111", "a.txt")], out=tmp_path / "p" / "q")
    assert code == 0
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700


def test_the_token_is_never_printed_and_never_sent_with_the_download(run):
    out, err, _, downloads, _, _ = run([att("121", "a.txt")])
    assert TOKEN not in out and TOKEN not in err
    assert all(TOKEN not in str(d) for d in downloads)  # the fake download takes no token argument


def test_listing_404_exits_2_with_a_workspace_hint(run):
    err404 = urllib.error.HTTPError("u", 404, "Not Found", {}, None)
    out, err, code, downloads, _, _ = run(fake=FakeAsana([], error=err404))
    assert code == 2 and downloads == []
    assert "HTTP 404" in err and "--token-secret" in err


def test_listing_5xx_failure_exits_1(run):
    _, err, code, downloads, _, _ = run(fake=FakeAsana([], error=RuntimeError("Asana request failed after 5 attempts")))
    assert code == 1 and downloads == [] and "nothing downloaded" in err


def test_bad_token_options_exit_2_before_any_read(run):
    out, err, code, downloads, fake, _ = run([att("131", "a.txt")], ["--token-project", "p"])
    assert code == 2 and fake.calls == [] and downloads == []


def test_unreadable_secret_exits_2(run):
    # fetch_token turns a gcloud failure into SetupError (exit 2) and prints it itself.
    _, _, code, downloads, fake, _ = run([att("132", "a.txt")],
                                         token_error=_asana.SetupError("gcloud could not read the secret"))
    assert code == 2 and fake.calls == [] and downloads == []


def test_token_options_reach_fetch_token(run):
    run([], ["--token-secret", "my-secret", "--token-project", "my-proj"])
    assert run.fetch_kwargs[-1] == {"secret_name": "my-secret", "project": "my-proj"}
    run([])
    assert run.fetch_kwargs[-1] == {}


def test_bad_task_exits_2(run):
    _, _, code, _, fake, _ = run([], task="not-a-task")
    assert code == 2 and fake.calls == []


def test_place_never_replaces_an_existing_file(tmp_path):
    part, dest = tmp_path / "a.part", tmp_path / "a"
    part.write_bytes(b"new")
    dest.write_bytes(b"old")
    assert dl.place(str(part), str(dest)) is False
    assert dest.read_bytes() == b"old" and not part.exists()
    part.write_bytes(b"new2")
    dest.unlink()
    assert dl.place(str(part), str(dest)) is True
    assert dest.read_bytes() == b"new2" and not part.exists()


class FakeResponse(io.BytesIO):
    """What urlopen returns: a context manager with read(n)."""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def test_real_download_streams_in_chunks_and_sends_no_headers(monkeypatch, tmp_path):
    payload = b"x" * (600 * 1024)  # more than two 256 KB chunks
    calls = []

    def fake_urlopen(*args, **kwargs):
        calls.append((args, kwargs))
        return FakeResponse(payload)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    target = tmp_path / "f.part"
    assert dl.download("https://storage.example/f?sig=1", str(target)) == len(payload)
    assert target.read_bytes() == payload
    # A plain URL string and a timeout: no Request object, so no Authorization header can ride along.
    assert calls == [(("https://storage.example/f?sig=1",), {"timeout": 60})]


def test_real_download_never_overwrites_a_file(monkeypatch, tmp_path):
    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: FakeResponse(b"new"))
    target = tmp_path / "f.part"
    target.write_bytes(b"old")
    with pytest.raises(FileExistsError):
        dl.download("https://storage.example/f", str(target))
    assert target.read_bytes() == b"old"


def test_real_download_failure_midway_raises(monkeypatch, tmp_path):
    class Dying(FakeResponse):
        def read(self, n=-1):
            raise ConnectionResetError("reset")

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: Dying(b""))
    with pytest.raises(ConnectionResetError):
        dl.download("https://storage.example/f", str(tmp_path / "f.part"))


def test_main_with_the_real_download_and_place(monkeypatch, capsys, tmp_path):
    seen = []

    def fake_urlopen(*args, **kwargs):
        seen.append((args, kwargs))
        return FakeResponse(b"abc")

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(dl, "fetch_token", lambda **k: TOKEN)
    monkeypatch.setattr(dl, "request", FakeAsana([att("141", "real.txt"), att("142", "dead.txt", url="https://x.example/dead")]))
    folder = tmp_path / "e2e"
    dl.main([TASK, "--out", str(folder)])
    out = capsys.readouterr().out
    assert (folder / "141_real.txt").read_bytes() == b"abc" and not list(folder.glob("*.part"))
    assert f"SAVED {folder / '141_real.txt'} 3 bytes" in out
    assert all(TOKEN not in repr(call) for call in seen) and len(seen) == 2


def test_place_without_hard_links_copies_into_a_new_file(tmp_path, monkeypatch):
    def no_links(src, dst):
        raise OSError(errno.EPERM, "no hard links here")

    monkeypatch.setattr(dl.os, "link", no_links)
    part, dest = tmp_path / "a.part", tmp_path / "a"
    part.write_bytes(b"new")
    assert dl.place(str(part), str(dest)) is True
    assert dest.read_bytes() == b"new" and not part.exists()


def test_place_without_hard_links_never_replaces_a_file(tmp_path, monkeypatch):
    def no_links(src, dst):
        raise OSError(errno.EPERM, "no hard links here")

    monkeypatch.setattr(dl.os, "link", no_links)
    part, dest = tmp_path / "b.part", tmp_path / "b"
    part.write_bytes(b"new")
    dest.write_bytes(b"MINE")  # appeared after the earlier existence check
    assert dl.place(str(part), str(dest)) is False
    assert dest.read_bytes() == b"MINE" and not part.exists()


def test_place_a_failed_copy_removes_only_the_file_it_created(tmp_path, monkeypatch):
    def no_links(src, dst):
        raise OSError(errno.EPERM, "no hard links here")

    def bad_copy(src, dst):
        dst.write(b"par")
        raise OSError(errno.ENOSPC, "disk full")

    monkeypatch.setattr(dl.os, "link", no_links)
    monkeypatch.setattr(dl.shutil, "copyfileobj", bad_copy)
    part, dest = tmp_path / "c.part", tmp_path / "c"
    part.write_bytes(b"new")
    with pytest.raises(OSError):
        dl.place(str(part), str(dest))
    assert not dest.exists()
