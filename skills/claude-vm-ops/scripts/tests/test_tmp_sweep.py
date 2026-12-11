"""Tests for tmp_sweep.py. They run against a fixture root, never the real /tmp.

Run them as a normal user: three tests need file permissions to apply, and root skips those.
"""
import importlib.util
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc (Linux)")

SCRIPT = str(Path(__file__).resolve().parents[1] / "tmp_sweep.py")
OLD = time.time() - 30 * 86400
NOT_ROOT = pytest.mark.skipif(os.geteuid() == 0, reason="root ignores file permissions")

_spec = importlib.util.spec_from_file_location("tmp_sweep", SCRIPT)
sweep_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sweep_mod)


def backdate(path):
    """Set an old mtime on a path and everything under it, deepest first."""
    path = Path(path)
    if path.is_dir() and not path.is_symlink():
        for child in path.iterdir():
            backdate(child)
    os.utime(path, (OLD, OLD), follow_symlinks=False)


def make(path, old=True):
    path = Path(path)
    path.mkdir(parents=True)
    (path / "f").write_text("x")
    if old:
        backdate(path)
    return path


@pytest.fixture(autouse=True)
def no_ctime_for_fixture_roots(monkeypatch):
    """main() does this for any root but /tmp. In-process tests call past main()."""
    monkeypatch.setattr(sweep_mod, "USE_CTIME", False)


@pytest.fixture
def box(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    return {"root": root, "logs": tmp_path / "logs", "cwd": tmp_path}


def sweep(box, *extra):
    cmd = [sys.executable, "-I", SCRIPT, "--root", str(box["root"]), "--log-dir", str(box["logs"]), *extra]
    return subprocess.run(cmd, cwd=box["cwd"], capture_output=True, text=True, timeout=60)


def planned(box, *extra):
    result = sweep(box, "--list", *extra)
    assert result.returncode == 0, result.stderr
    return {json.loads(line)["path"] for line in result.stdout.splitlines()}


def item(path, days=3):
    return {"path": str(path), "bytes": 1, "kind": "other", "days": days}


def test_dry_run_plans_old_items_and_deletes_nothing(box):
    session = make(box["root"] / "claude-1001" / "proj" / "sess")
    other = make(box["root"] / "old-venv")
    result = sweep(box, "--list")
    assert result.returncode == 0, result.stderr
    assert "dry run: nothing deleted" in result.stderr
    assert {json.loads(line)["path"] for line in result.stdout.splitlines()} == {str(session), str(other)}
    assert session.exists() and other.exists()
    assert not box["logs"].exists()


def test_execute_deletes_old_items_and_writes_manifest(box):
    session = make(box["root"] / "claude-1001" / "proj" / "sess")
    other = make(box["root"] / "old-venv")
    loose = box["root"] / "old-file"
    loose.write_text("x")
    backdate(loose)
    result = sweep(box, "--execute")
    assert result.returncode == 0, result.stdout
    assert not session.exists() and not other.exists() and not loose.exists()
    manifests = list(box["logs"].glob("*.jsonl"))
    assert len(manifests) == 1
    lines = [json.loads(line) for line in manifests[0].read_text().splitlines()]
    assert len([x for x in lines if "kind" in x]) == 3
    assert {x["path"] for x in lines if x.get("result") == "deleted"} == {str(session), str(other), str(loose)}
    assert lines[-1]["summary"]["deleted"] == 3


def test_recent_file_deep_inside_old_folder_keeps_it(box):
    keep = make(box["root"] / "busy")
    (keep / "sub").mkdir()
    (keep / "sub" / "new").write_text("x")
    os.utime(keep, (OLD, OLD))
    os.utime(keep / "sub", (OLD, OLD))
    assert sweep(box, "--execute").returncode == 0
    assert (keep / "sub" / "new").exists()


def test_idle_windows_differ_by_kind(box):
    four_days = time.time() - 4 * 86400
    session = make(box["root"] / "claude-1001" / "proj" / "sess", old=False)
    other = make(box["root"] / "other", old=False)
    for path in (session / "f", session, other / "f", other):
        os.utime(path, (four_days, four_days))
    assert planned(box) == {str(session)}


def test_system_items_are_kept(box):
    names = [".X11-unix", ".ICE-unix", ".git", "snap-private-tmp", "tmux-1001", "systemd-private-abc"]
    paths = [make(box["root"] / n) for n in names]
    assert sweep(box, "--execute").returncode == 0
    assert all(p.exists() for p in paths)


def test_folder_holding_git_is_kept_and_named(box):
    clone = make(box["root"] / "claude-1001" / "proj" / "sess" / "repo" / ".git")
    plain = make(box["root"] / "plain")
    session = box["root"] / "claude-1001" / "proj" / "sess"
    backdate(session)
    result = sweep(box, "--execute")
    assert result.returncode == 0, result.stdout
    assert clone.exists()
    assert str(session) in result.stdout
    assert "hold a .git entry: 1 items" in result.stdout
    assert not plain.exists(), "positive control: the same run must delete a plain old folder"


def test_git_file_from_a_worktree_keeps_the_folder(box):
    session = make(box["root"] / "claude-1001" / "proj" / "sess")
    (session / "wt").mkdir()
    (session / "wt" / ".git").write_text("gitdir: /somewhere\n")
    backdate(session)
    assert planned(box) == set()


def test_empty_git_file_in_a_uv_cache_does_not_keep_it(box):
    cache = make(box["root"] / "uv-cache")
    (cache / ".git").write_text("")
    backdate(cache)
    assert planned(box) == {str(cache)}


def test_report_names_every_folder_kept_for_git(box):
    paths = []
    for n in range(20):
        repo = make(box["root"] / f"clone{n:02d}" / ".git")
        paths.append(repo.parent)
        backdate(repo.parent)
    result = sweep(box)
    assert result.returncode == 0, result.stdout
    assert all(str(p) in result.stdout for p in paths)


def test_stale_socket_file_keeps_its_folder(box):
    keep = make(box["root"] / "keep")
    server = socket.socket(socket.AF_UNIX)
    server.bind(str(keep / "s"))
    server.close()
    backdate(keep)
    plain = make(box["root"] / "plain")
    assert sweep(box, "--execute").returncode == 0
    assert (keep / "s").exists()
    assert not plain.exists(), "positive control: the same run must delete a plain old folder"


def test_fresh_ctime_with_old_mtime_keeps_item(box, monkeypatch):
    unpacked = make(box["root"] / "unpacked")
    device = os.lstat(box["root"]).st_dev
    monkeypatch.setattr(sweep_mod, "USE_CTIME", True)
    assert sweep_mod.scan(str(unpacked), time.time() - 86400, device)[1] is True
    monkeypatch.setattr(sweep_mod, "USE_CTIME", False)
    assert sweep_mod.scan(str(unpacked), time.time() - 86400, device)[1] is False


def test_dry_run_over_a_limit_exits_0_and_says_so(box):
    make(box["root"] / "old-venv")
    result = sweep(box, "--max-gb", "0")
    assert result.returncode == 0, result.stdout
    assert "would abort" in result.stdout
    assert "dry run: nothing deleted" in result.stdout


def test_terminated_run_prints_interrupted(box, monkeypatch, capsys):
    first = make(box["root"] / "first")

    def killed(root, path):
        sweep_mod.interrupted(15, None)

    monkeypatch.setattr(sweep_mod, "remove", killed)
    device = os.lstat(box["root"]).st_dev
    counts = sweep_mod.run_deletes(str(box["root"]), [item(first)], device)
    assert counts[2] == 1
    assert "INTERRUPTED" in capsys.readouterr().out


def test_list_to_a_full_device_exits_1(box):
    make(box["root"] / "old-venv")
    cmd = [sys.executable, "-I", SCRIPT, "--root", str(box["root"]), "--log-dir", str(box["logs"]), "--list"]
    with open("/dev/full", "w") as full:
        result = subprocess.run(cmd, cwd=box["cwd"], stdout=full, stderr=subprocess.PIPE, text=True, timeout=60)
    assert result.returncode == 1, result.stderr
    assert "ABORT" in result.stderr


def test_live_socket_keeps_its_folder(box):
    live = make(box["root"] / "live")
    plain = make(box["root"] / "plain")
    server = socket.socket(socket.AF_UNIX)
    try:
        server.bind(str(live / "s"))
        server.listen(1)
        backdate(live)
        result = sweep(box, "--execute")
    finally:
        server.close()
    assert result.returncode == 0, result.stdout
    assert live.exists(), "the folder with a live socket must stay"
    assert not plain.exists(), "positive control: the same run must delete a plain old folder"


def run_while(box, live, **popen):
    """Run a sweep while a process holds live. Assert live stays and a plain folder goes."""
    plain = make(box["root"] / "plain")
    proc = subprocess.Popen(**popen)
    try:
        time.sleep(0.3)
        assert proc.poll() is None
        result = sweep(box, "--execute")
    finally:
        proc.kill()
        proc.wait()
    assert result.returncode == 0, result.stdout
    assert live.exists()
    assert not plain.exists(), "positive control: the same run must delete a plain old folder"


def test_process_cwd_keeps_its_folder(box):
    live = make(box["root"] / "live")
    run_while(box, live, args=["sleep", "30"], cwd=live)


def test_absolute_command_line_path_keeps_its_folder(box):
    live = make(box["root"] / "live")
    run_while(box, live, args=[sys.executable, "-c", "import time; time.sleep(30)", str(live / "f")], cwd=box["cwd"])


def test_environment_path_keeps_its_folder(box):
    live = make(box["root"] / "live")
    env = dict(os.environ, HELD=str(live))
    run_while(box, live, args=["sleep", "30"], cwd=box["cwd"], env=env)


def test_bare_relative_script_name_keeps_it(box):
    script = box["root"] / "job.py"
    script.write_text("import time\ntime.sleep(30)\n")
    backdate(script)
    run_while(box, script, args=[sys.executable, "-I", "job.py"], cwd=box["root"])


def test_option_value_relative_path_keeps_its_folder(box):
    live = make(box["root"] / "live")
    run_while(box, live, args=[sys.executable, "-c", "import time; time.sleep(30)", "--conf=live/f"], cwd=box["root"])


def test_relative_command_line_path_keeps_its_folder(box):
    live = make(box["root"] / "live", old=False)
    (live / "job.py").write_text("import time\ntime.sleep(30)\n")
    backdate(live)
    run_while(box, live, args=[sys.executable, "-I", "live/job.py"], cwd=box["root"])


def write_job(live):
    (live / "job.py").write_text("import time\ntime.sleep(30)\n")
    backdate(live)


def test_command_line_path_through_a_symlink_keeps_the_real_folder(box):
    live = make(box["root"] / "live", old=False)
    write_job(live)
    (box["root"] / "alias").symlink_to(live)
    run_while(box, live, args=[sys.executable, "-I", str(box["root"] / "alias" / "job.py")], cwd=box["cwd"])


def test_relative_path_through_a_symlink_keeps_the_real_folder(box):
    live = make(box["root"] / "live", old=False)
    write_job(live)
    (box["root"] / "alias").symlink_to(live)
    run_while(box, live, args=[sys.executable, "-I", "alias/job.py"], cwd=box["root"])


def test_command_line_path_with_dot_dot_keeps_the_real_folder(box):
    live = make(box["root"] / "live", old=False)
    write_job(live)
    other = make(box["root"] / "other", old=False)
    path = f"{other}/../live/job.py"
    run_while(box, live, args=[sys.executable, "-I", path], cwd=box["cwd"])


def test_environment_path_through_a_symlink_keeps_the_real_folder(box):
    live = make(box["root"] / "live")
    (box["root"] / "alias").symlink_to(live)
    env = dict(os.environ, HELD=str(box["root"] / "alias"))
    run_while(box, live, args=["sleep", "30"], cwd=box["cwd"], env=env)


def test_running_program_keeps_its_folder(box):
    live = make(box["root"] / "live", old=False)
    shutil.copy(shutil.which("sleep"), live / "tool")
    backdate(live)
    run_while(box, live, args=["sleep", "30"], executable=str(live / "tool"), cwd=box["cwd"])


@pytest.mark.parametrize("name", ["link", "claude-1001"])
def test_top_level_symlink_and_its_target_are_kept(box, name):
    target = make(box["cwd"] / "outside" / "proj" / "sess")
    link = box["root"] / name
    link.symlink_to(box["cwd"] / "outside")
    os.utime(link, (OLD, OLD), follow_symlinks=False)
    plain = make(box["root"] / "plain")
    assert sweep(box, "--execute").returncode == 0
    assert link.is_symlink()
    assert (target / "f").exists()
    assert not plain.exists(), "positive control: the same run must delete a plain old folder"


@pytest.mark.parametrize("parts", [("claude-1001", "checkout"), ("claude-1001",)])
def test_checkout_above_session_level_is_kept_whole(box, parts):
    checkout = box["root"].joinpath(*parts)
    git = make(checkout / ".git")
    src = make(checkout / "src")
    backdate(box["root"] / "claude-1001")
    plain = make(box["root"] / "plain")
    result = sweep(box, "--execute")
    assert result.returncode == 0, result.stdout
    assert git.exists() and src.exists()
    assert not plain.exists(), "positive control: the same run must delete a plain old folder"


def test_item_that_changes_during_the_process_read_is_kept(box, monkeypatch):
    old = make(box["root"] / "old")
    real = sweep_mod.live_references

    def change_then_read():
        (old / "new").write_text("x")
        return real()

    monkeypatch.setattr(sweep_mod, "live_references", change_then_read)
    device = os.lstat(box["root"]).st_dev
    counts = sweep_mod.run_deletes(str(box["root"]), [item(old)], device)
    assert counts[:3] == (0, 1, 0)
    assert (old / "new").exists()


def test_failed_result_write_stops_the_run(box, capsys):
    first = make(box["root"] / "first")
    second = make(box["root"] / "second")
    device = os.lstat(box["root"]).st_dev
    full = open("/dev/full", "w", buffering=1)
    try:
        record = sweep_mod.Recorder(full)
        counts = sweep_mod.run_deletes(str(box["root"]), [item(first), item(second)], device, record)
    finally:
        try:
            full.close()
        except OSError:
            pass  # closing /dev/full raises too: the failed line is still buffered
    assert record.ok is False
    assert counts[0] == 1 and counts[2] == 1
    assert not first.exists() and second.exists()
    out = capsys.readouterr().out
    assert "WARNING" in out and "STOPPED" in out


def test_session_symlink_does_not_escape_root(box):
    target = make(box["cwd"] / "outside")
    project = box["root"] / "claude-1001" / "proj"
    project.mkdir(parents=True)
    (project / "sess").symlink_to(target)
    os.utime(project / "sess", (OLD, OLD), follow_symlinks=False)
    plain = make(project / "plain")
    assert sweep(box, "--execute").returncode == 0
    assert (target / "f").exists()
    assert not plain.exists(), "positive control: the same run must delete a plain old session"


def test_ancestor_swapped_for_symlink_does_not_escape_root(box, capsys):
    outside = make(box["cwd"] / "outside" / "sess")
    project = box["root"] / "claude-1001" / "proj"
    make(project / "sess")
    shutil.rmtree(project)
    project.symlink_to(box["cwd"] / "outside")
    device = os.lstat(box["root"]).st_dev
    counts = sweep_mod.run_deletes(str(box["root"]), [item(project / "sess")], device)
    assert counts[2] == 1, "the delete must fail, not follow the symlink"
    assert (outside / "f").exists()
    assert "FAILED" in capsys.readouterr().out


def test_item_changed_since_planning_is_skipped(box):
    old = make(box["root"] / "old")
    (old / "new").write_text("x")
    device = os.lstat(box["root"]).st_dev
    counts = sweep_mod.run_deletes(str(box["root"]), [item(old)], device)
    assert counts == (0, 1, 0, 0)
    assert old.exists()


def test_later_item_that_becomes_live_during_the_run_is_skipped(box, monkeypatch):
    first = make(box["root"] / "first")
    second = make(box["root"] / "second")
    real_remove = sweep_mod.remove
    held = []

    def remove_then_hold(root, path):
        real_remove(root, path)
        held.append(subprocess.Popen(["sleep", "30"], cwd=second))
        time.sleep(0.3)

    monkeypatch.setattr(sweep_mod, "remove", remove_then_hold)
    device = os.lstat(box["root"]).st_dev
    try:
        counts = sweep_mod.run_deletes(str(box["root"]), [item(first), item(second)], device)
    finally:
        for proc in held:
            proc.kill()
            proc.wait()
    assert counts[:3] == (1, 1, 0)
    assert not first.exists() and second.exists()


def test_interrupt_stops_the_run_and_counts_as_failed(box, monkeypatch, capsys):
    first = make(box["root"] / "first")
    second = make(box["root"] / "second")

    def interrupted(root, path):
        raise KeyboardInterrupt

    monkeypatch.setattr(sweep_mod, "remove", interrupted)
    device = os.lstat(box["root"]).st_dev
    counts = sweep_mod.run_deletes(str(box["root"]), [item(first), item(second)], device)
    assert counts[2] == 1
    assert first.exists() and second.exists()
    assert "INTERRUPTED" in capsys.readouterr().out


def test_non_utf8_name_does_not_crash(box):
    bad = os.fsencode(box["root"]) + b"/bad\xff"
    os.mkdir(bad)
    os.utime(bad, (OLD, OLD))
    assert sweep(box, "--list").returncode == 0
    assert sweep(box, "--execute").returncode == 0
    assert not os.path.exists(bad)


def test_over_item_limit_aborts_and_deletes_nothing(box):
    old = make(box["root"] / "old-venv")
    result = sweep(box, "--execute", "--max-items", "0")
    assert result.returncode == 1
    assert "ABORT" in result.stdout
    assert old.exists()
    assert not box["logs"].exists()


def test_over_size_limit_aborts_and_deletes_nothing(box):
    old = make(box["root"] / "old-venv")
    result = sweep(box, "--execute", "--max-gb", "0")
    assert result.returncode == 1
    assert old.exists()


def test_manifest_failure_aborts_before_any_delete(box):
    old = make(box["root"] / "old-venv")
    box["logs"].write_text("a file where the folder should go")
    result = sweep(box, "--execute")
    assert result.returncode == 1
    assert "ABORT" in result.stdout
    assert old.exists()


@NOT_ROOT
def test_unreadable_folder_is_kept(box):
    locked = make(box["root"] / "locked")
    inner = locked / "inner"
    inner.mkdir()
    inner.chmod(0)
    os.utime(inner, (OLD, OLD))
    os.utime(locked, (OLD, OLD))
    try:
        assert sweep(box, "--execute").returncode == 0
        assert inner.exists()
    finally:
        inner.chmod(0o700)


@NOT_ROOT
def test_failed_delete_exits_3(box):
    stuck = make(box["root"] / "stuck")
    stuck.chmod(0o500)
    os.utime(stuck, (OLD, OLD))
    try:
        result = sweep(box, "--execute")
        assert result.returncode == 3, result.stdout
        assert "FAILED" in result.stdout
        assert "failed 1" in result.stdout
    finally:
        stuck.chmod(0o700)


@NOT_ROOT
def test_real_tmp_needs_root(box):
    result = subprocess.run([sys.executable, "-I", SCRIPT], cwd=box["cwd"], capture_output=True, text=True, timeout=30)
    assert result.returncode == 2


@pytest.mark.parametrize("bad", ["/", "/no/such/folder"])
def test_bad_root_is_a_usage_error(box, bad):
    result = subprocess.run([sys.executable, "-I", SCRIPT, "--root", bad], cwd=box["cwd"], capture_output=True, text=True, timeout=30)
    assert result.returncode == 2
    assert "USAGE" in result.stdout


def test_list_with_execute_is_a_usage_error(box):
    old = make(box["root"] / "old-venv")
    assert sweep(box, "--list", "--execute").returncode == 2
    assert old.exists()
