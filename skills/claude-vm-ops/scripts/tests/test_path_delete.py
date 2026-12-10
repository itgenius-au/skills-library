"""Tests for path_delete.py. They run on fixture folders under pytest's tmp_path.

The positive control is a real child process whose working folder is a fixture folder.
"""
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT = str(Path(__file__).resolve().parents[1] / "path_delete.py")
_spec = importlib.util.spec_from_file_location("path_delete", SCRIPT)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

OLD = time.time() - 30 * 86400
pytestmark = pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")


def backdate(path):
    path = Path(path)
    if path.is_dir() and not path.is_symlink():
        for child in path.iterdir():
            backdate(child)
    os.utime(path, (OLD, OLD), follow_symlinks=False)


def make(path, old=True):
    path = Path(path)
    path.mkdir(parents=True)
    (path / "f").write_text("x" * 5000)
    if old:
        backdate(path)
    return path


@pytest.fixture
def box(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, "USE_CTIME", False)
    live = tmp_path / "live-control"
    live.mkdir()
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], cwd=live)
    time.sleep(0.3)
    yield {"tmp": tmp_path, "live": live, "logs": tmp_path / "logs", "child": child}
    child.kill()
    child.wait()


def run(box, lines, *extra, control=None):
    paths = box["tmp"] / "approved.txt"
    paths.write_text("\n".join(str(x) for x in lines) + "\n")
    return mod.main(["--paths", str(paths), "--control", str(control or box["live"]),
                     "--log-dir", str(box["logs"]), "--df-path", str(box["tmp"]), "--no-root-check", *extra])


def results(capsys):
    out = capsys.readouterr().out
    rows = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
    return {r["path"]: r["result"] for r in rows if "path" in r}, out


def test_dry_run_deletes_nothing_and_writes_no_manifest(box, capsys):
    a = make(box["tmp"] / "a")
    assert run(box, [a]) == 0
    got, out = results(capsys)
    assert got[str(a)] == "would delete"
    assert a.exists() and not box["logs"].exists()
    assert "dry run: nothing deleted" in out
    assert "control:" in out


def test_execute_deletes_and_writes_manifest_with_df(box, capsys):
    a = make(box["tmp"] / "a")
    assert run(box, [a], "--execute") == 0
    got, out = results(capsys)
    assert got[str(a)] == "deleted" and not a.exists()
    manifest = next(box["logs"].glob("*-paths.jsonl"))
    lines = [json.loads(line) for line in manifest.read_text().splitlines()]
    assert lines[0] == {"control": str(box["live"])}
    assert lines[1] == {"planned": str(a), "rebuildable": False}
    deleted = [line for line in lines if line.get("result") == "deleted"]
    assert len(deleted) == 1 and "df_freed_gb" in deleted[0]
    assert lines[-1]["summary"]["deleted"] == 1


def test_control_with_no_live_process_aborts(box, capsys):
    a = make(box["tmp"] / "a")
    idle = make(box["tmp"] / "idle")
    assert run(box, [a], "--execute", control=idle) == 1
    assert "positive control" in capsys.readouterr().out
    assert a.exists() and not box["logs"].exists()


def test_live_cwd_keeps_the_path(box, capsys):
    inner = make(box["tmp"] / "outer" / "inner")
    backdate(box["tmp"] / "outer")
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], cwd=inner)
    try:
        time.sleep(0.3)
        assert run(box, [box["tmp"] / "outer"], "--execute") == 0
    finally:
        child.kill()
        child.wait()
    got, _ = results(capsys)
    assert got[str(box["tmp"] / "outer")] == "kept: a live process names it"
    assert inner.exists()


def test_command_line_mention_keeps_the_path(box, capsys):
    a = make(box["tmp"] / "a")
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", f"{a}/f"])
    try:
        time.sleep(0.3)
        assert run(box, [a], "--execute") == 0
    finally:
        child.kill()
        child.wait()
    got, _ = results(capsys)
    assert got[str(a)].startswith("kept: a live process") and a.exists()


def test_recent_change_keeps_it_unless_rebuildable(box, capsys):
    a = make(box["tmp"] / "a")
    (a / "new").write_text("fresh")
    cache = make(box["tmp"] / "cache")
    (cache / "new").write_text("fresh")
    assert run(box, [a, f"rebuildable: {cache}"], "--execute") == 0
    got, _ = results(capsys)
    assert got[str(a)].startswith("kept: changed 0.0 days ago") and a.exists()
    assert got[str(cache)] == "deleted" and not cache.exists()


def test_min_idle_days_zero_skips_the_age_test(box, capsys):
    a = make(box["tmp"] / "a", old=False)
    assert run(box, [a], "--execute", "--min-idle-days", "0") == 0
    assert not a.exists()


def test_symlink_is_kept_and_its_target_untouched(box, capsys):
    target = make(box["tmp"] / "target")
    link = box["tmp"] / "link"
    link.symlink_to(target)
    assert run(box, [link], "--execute") == 0
    got, _ = results(capsys)
    assert got[str(link)] == "kept: symlink or not canonical"
    assert target.exists() and link.is_symlink()


def test_path_through_a_symlinked_parent_is_kept(box, capsys):
    target = make(box["tmp"] / "real" / "x")
    (box["tmp"] / "via").symlink_to(box["tmp"] / "real")
    assert run(box, [box["tmp"] / "via" / "x"], "--execute") == 0
    got, _ = results(capsys)
    assert got[str(box["tmp"] / "via" / "x")] == "kept: symlink or not canonical"
    assert target.exists()


def test_gone_path_is_reported_and_not_a_failure(box, capsys):
    assert run(box, [box["tmp"] / "never-there"], "--execute") == 0
    got, _ = results(capsys)
    assert got[str(box["tmp"] / "never-there")] == "gone"


@pytest.mark.parametrize("path", ["/tmp", "/home/someone", "/etc/ssh", "/var/log/syslog", "/usr/local"])
def test_protected_paths_are_refused(path):
    assert mod.protected(path)


def test_ordinary_paths_are_not_protected():
    assert mod.protected("/tmp/uv-cache-x") is None
    assert mod.protected("/home/someone/.npm/_cacache") is None


def test_mount_under_the_path_keeps_it(box, capsys, monkeypatch):
    a = make(box["tmp"] / "a")
    monkeypatch.setattr(mod, "mount_points", lambda: ["/", str(a / "mnt")])
    assert run(box, [a], "--execute") == 0
    got, _ = results(capsys)
    assert got[str(a)] == "kept: a mount point is at or under it" and a.exists()


def test_bad_paths_file_is_a_usage_error(box, capsys):
    a = make(box["tmp"] / "a")
    assert run(box, ["relative/path"], "--execute") == 2
    assert run(box, [a, a], "--execute") == 2
    assert run(box, [f"{a}/../a"], "--execute") == 2
    assert run(box, [], "--execute") == 2
    assert a.exists()


def test_needs_root_without_the_test_flag(box, capsys):
    if os.geteuid() == 0:
        pytest.skip("runs as root")
    paths = box["tmp"] / "p.txt"
    paths.write_text("/tmp/x\n")
    assert mod.main(["--paths", str(paths), "--control", str(box["live"])]) == 2


def test_failed_delete_exits_3_and_continues(box, capsys, monkeypatch):
    a = make(box["tmp"] / "a")
    b = make(box["tmp"] / "b")
    real = mod.remove

    def flaky(path):
        if path == str(a):
            raise OSError("disk says no")
        real(path)

    monkeypatch.setattr(mod, "remove", flaky)
    assert run(box, [a, b], "--execute") == 3
    got, _ = results(capsys)
    assert got[str(a)] == "FAILED" and got[str(b)] == "deleted"


def test_interrupt_stops_and_later_paths_are_untouched(box, capsys, monkeypatch):
    a = make(box["tmp"] / "a")
    b = make(box["tmp"] / "b")

    def stop(path):
        raise KeyboardInterrupt("signal 15")

    monkeypatch.setattr(mod, "remove", stop)
    assert run(box, [a, b], "--execute") == 3
    got, out = results(capsys)
    assert got[str(a)] == "INTERRUPTED" and str(b) not in got
    assert a.exists() and b.exists()


def test_manifest_failure_aborts_before_any_delete(box, capsys):
    a = make(box["tmp"] / "a")
    box["logs"].write_text("not a folder")
    assert run(box, [a], "--execute") == 1
    assert a.exists()


def test_ancestor_swapped_for_a_symlink_is_not_followed(box, tmp_path):
    outside = make(tmp_path / "outside" / "x")
    parent = tmp_path / "p"
    parent.symlink_to(tmp_path / "outside")
    with pytest.raises(OSError):
        mod.remove(str(parent / "x"))
    assert outside.exists()


def test_help_runs():
    result = subprocess.run([sys.executable, "-I", SCRIPT, "--help"], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and "Exit codes" in result.stdout


# --- review fixes (2026-11-24) -------------------------------------------------


def test_parent_chain_counts_by_its_links_not_its_command_line(box, monkeypatch):
    a = make(box["tmp"] / "a")
    by_cwd = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], cwd=a)
    by_arg = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)", f"{a}/f"])
    try:
        time.sleep(0.3)
        monkeypatch.setattr(mod, "ancestors", lambda: {str(by_cwd.pid), str(by_arg.pid)})
        assert mod.live_pids(str(a), strict=False) == [by_cwd.pid]
    finally:
        for c in (by_cwd, by_arg):
            c.kill()
            c.wait()


def test_strict_read_failure_aborts(monkeypatch):
    with pytest.raises(mod.Abort):
        mod._failed("/proc/1/environ", PermissionError(13, "denied"), True)
    mod._failed("/proc/1/environ", FileNotFoundError(2, "gone"), True)
    mod._failed("/proc/1/environ", PermissionError(13, "denied"), False)


def test_dry_run_exits_3_when_a_check_fails(box, capsys, monkeypatch):
    a = make(box["tmp"] / "a")

    def bad():
        raise mod.Abort("cannot read /proc/self/mountinfo")

    monkeypatch.setattr(mod, "mount_points", bad)
    assert run(box, [a]) == 3
    assert a.exists()


def test_missing_control_path_aborts(box, capsys):
    a = make(box["tmp"] / "a")
    assert run(box, [a], "--execute", control=box["tmp"] / "no-such") == 1
    assert a.exists()


def test_delete_never_enters_another_device(tmp_path):
    tree = tmp_path / "t"
    (tree / "sub").mkdir(parents=True)
    (tree / "sub" / "f").write_text("x")
    fd = os.open(str(tmp_path), os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(OSError):
            mod.rmtree_one_device(fd, "t", os.lstat(tree).st_dev + 1)
    finally:
        os.close(fd)
    assert (tree / "sub" / "f").exists()


def test_a_process_reaped_during_the_read_does_not_abort():
    mod._failed("/proc/999999999/cwd", PermissionError(13, "denied"), True)
    with pytest.raises(mod.Abort):
        mod._failed(f"/proc/{os.getpid()}/cwd", PermissionError(13, "denied"), True)
