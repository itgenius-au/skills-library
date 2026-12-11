"""Tests for plugins_sweep.py. They run against a fixture home root, never the real /home.

The process readers are replaced in-process, except in the live-process tests, which start a
real child process.
"""
import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc (Linux)")

SCRIPT = str(Path(__file__).resolve().parents[1] / "plugins_sweep.py")
_spec = importlib.util.spec_from_file_location("plugins_sweep", SCRIPT)
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)

NOW = time.time()
DAY = 86400
OLDEST = NOW - 10 * DAY  # the account's oldest running claude process started 10 days ago


@pytest.fixture
def box(tmp_path, monkeypatch):
    home_root = tmp_path / "home"
    home = home_root / "acct"
    plugins = home / ".claude" / "plugins"
    (plugins / "cache").mkdir(parents=True)
    state = {"starts": {os.getuid(): OLDEST}, "refs": ""}
    monkeypatch.setattr(mod, "claude_starts", lambda: dict(state["starts"]))
    monkeypatch.setattr(mod, "live_references", lambda: state["refs"])
    return {"root": home_root, "home": home, "plugins": plugins, "logs": tmp_path / "logs", "state": state}


def version(box, name, age_days, plugin="my-plugin", market="my-marketplace"):
    path = box["plugins"] / "cache" / market / plugin / name
    (path / "skills").mkdir(parents=True)
    (path / "skills" / "SKILL.md").write_text("x" * 5000)
    t = NOW - age_days * DAY
    for p in (path / "skills" / "SKILL.md", path / "skills", path):
        os.utime(p, (t, t))
    return path


def trash(box, name, age_days):
    path = box["plugins"] / ".trash" / name
    path.mkdir(parents=True)
    (path / "f").write_text("y" * 5000)
    t = NOW - age_days * DAY
    os.utime(path / "f", (t, t))
    os.utime(path, (t, t))
    return path


def run(box, *extra, capsys=None):
    code = mod.main(["--home-root", str(box["root"]), "--log-dir", str(box["logs"]), *extra])
    return code


def planned(box, capsys):
    code = run(box, "--list")
    out = capsys.readouterr()
    assert code == 0, out.err
    return {json.loads(line)["path"] for line in out.out.splitlines()}, out.err


def series(box, ages):
    return [version(box, f"v{i:02d}", a) for i, a in enumerate(ages)]


def test_keep_rule_newest_five_anchor_and_newer(box, capsys):
    # 12 versions, ages 30..19 days: all older than the oldest process (10 days).
    vs = series(box, list(range(30, 18, -1)))
    got, err = planned(box, capsys)
    # newest 5 (ages 23..19) kept; the anchor (newest older than the process) is among them.
    assert got == {str(p) for p in vs[:7]}
    assert "dry run: nothing deleted" in err
    assert all(p.exists() for p in vs)
    assert not box["logs"].exists()


def test_every_version_newer_than_the_oldest_process_is_kept(box, capsys):
    old = series(box, [40, 39, 38])
    new = [version(box, f"n{i}", a) for i, a in enumerate([9, 8, 7, 6, 5, 4, 3, 2])]
    got, _ = planned(box, capsys)
    # anchor = v02 (age 38) is kept; v00 and v01 go; all 8 newer ones stay.
    assert got == {str(old[0]), str(old[1])}
    assert all(str(p) not in got for p in new)


def test_anchor_is_kept_even_outside_the_newest_five(box, capsys):
    old = series(box, [50, 40, 30])
    for i in range(6):
        version(box, f"n{i}", 5 - i * 0.5)
    got, _ = planned(box, capsys)
    assert str(old[2]) not in got  # anchor
    assert got == {str(old[0]), str(old[1])}


def test_five_or_fewer_versions_plan_nothing(box, capsys):
    series(box, [90, 80, 70, 60, 50])
    got, _ = planned(box, capsys)
    assert got == set()


def test_plugins_are_judged_separately(box, capsys):
    a = [version(box, f"a{i}", 30 - i, plugin="p1") for i in range(7)]
    b = [version(box, f"b{i}", 30 - i, plugin="p2") for i in range(6)]
    got, _ = planned(box, capsys)
    assert got == {str(a[0]), str(a[1]), str(b[0])}


def test_live_reference_keeps_a_version(box, capsys):
    vs = series(box, list(range(30, 22, -1)))
    box["state"]["refs"] = f"/usr/bin/node\n{vs[1]}/skills/SKILL.md\n"
    got, _ = planned(box, capsys)
    assert str(vs[1]) not in got and str(vs[0]) in got


def test_installed_plugins_path_keeps_a_version(box, capsys):
    vs = series(box, list(range(30, 22, -1)))
    (box["plugins"] / "installed_plugins.json").write_text(json.dumps(
        {"version": 2, "plugins": {"my-plugin@my-marketplace": [{"scope": "project", "installPath": str(vs[0])}]}}))
    got, _ = planned(box, capsys)
    assert str(vs[0]) not in got and str(vs[1]) in got


def test_unreadable_installed_plugins_skips_the_account(box, capsys):
    series(box, list(range(30, 22, -1)))
    (box["plugins"] / "installed_plugins.json").write_text("{not json")
    got, err = planned(box, capsys)
    assert got == set() and "cannot read installed_plugins.json" in err


def test_account_without_a_claude_process_is_skipped(box, capsys):
    series(box, list(range(30, 18, -1)))
    box["state"]["starts"] = {}
    got, err = planned(box, capsys)
    assert got == set() and "no running claude process, skipped" in err


def test_symlinked_version_is_not_planned(box, capsys, tmp_path):
    series(box, list(range(30, 23, -1)))
    target = tmp_path / "elsewhere"
    target.mkdir()
    link = box["plugins"] / "cache" / "my-marketplace" / "my-plugin" / "link"
    link.symlink_to(target)
    got, _ = planned(box, capsys)
    assert str(link) not in got and target.exists()


def test_trash_rule(box, capsys):
    old = trash(box, "old", 20)
    new = trash(box, "new", 2)
    named = trash(box, "named", 30)
    box["state"]["refs"] = f"{named}/f"
    got, _ = planned(box, capsys)
    assert got == {str(old)}
    assert new.exists() and named.exists()


def test_execute_deletes_writes_manifest_and_keeps_the_rest(box, capsys):
    vs = series(box, list(range(30, 18, -1)))
    old_trash = trash(box, "t1", 20)
    code = run(box, "--execute")
    out = capsys.readouterr().out
    assert code == 0, out
    assert [p.exists() for p in vs] == [False] * 7 + [True] * 5
    assert not old_trash.exists()
    manifests = list(box["logs"].glob("*-plugins.jsonl"))
    assert len(manifests) == 1
    lines = [json.loads(line) for line in manifests[0].read_text().splitlines()]
    assert sum(1 for line in lines if line.get("result") == "deleted") == 8
    assert lines[-1]["summary"]["deleted"] == 8
    assert "manifest:" in out


def test_manifest_holds_the_plan_before_the_first_delete(box, capsys, monkeypatch):
    series(box, list(range(30, 22, -1)))
    seen = []
    real_remove = mod.remove

    def spy(root, path):
        manifest = next(box["logs"].glob("*-plugins.jsonl"))
        seen.append(sum(1 for line in manifest.read_text().splitlines() if '"kind"' in line))
        real_remove(root, path)

    monkeypatch.setattr(mod, "remove", spy)
    assert run(box, "--execute") == 0
    assert seen and seen[0] == 3


def test_version_that_becomes_live_before_its_delete_is_kept(box, capsys, monkeypatch):
    vs = series(box, list(range(30, 22, -1)))
    reads = {"n": 0}

    def refs():
        reads["n"] += 1
        return "" if reads["n"] == 1 else f"{vs[0]}/skills"

    monkeypatch.setattr(mod, "live_references", refs)
    assert run(box, "--execute", "--refresh-seconds", "0") == 0
    assert vs[0].exists() and not vs[1].exists()


def test_account_whose_processes_all_ended_keeps_everything_at_delete(box, capsys, monkeypatch):
    vs = series(box, list(range(30, 22, -1)))
    calls = {"n": 0}

    def starts():
        calls["n"] += 1
        return {os.getuid(): OLDEST} if calls["n"] == 1 else {}

    monkeypatch.setattr(mod, "claude_starts", starts)
    assert run(box, "--execute", "--refresh-seconds", "0") == 0
    assert all(p.exists() for p in vs)


def test_older_session_started_since_planning_keeps_the_version(box, capsys, monkeypatch):
    vs = series(box, list(range(30, 22, -1)))
    calls = {"n": 0}

    def starts():
        calls["n"] += 1
        return {os.getuid(): OLDEST if calls["n"] == 1 else NOW - 40 * DAY}

    monkeypatch.setattr(mod, "claude_starts", starts)
    assert run(box, "--execute", "--refresh-seconds", "0") == 0
    assert all(p.exists() for p in vs)


def test_version_swapped_for_a_symlink_is_not_followed(box, capsys, monkeypatch, tmp_path):
    vs = series(box, list(range(30, 22, -1)))
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("k")
    real_recheck = mod.recheck

    def swap(item, starts, refs, mounts=()):
        why = real_recheck(item, starts, refs, mounts)
        if item["path"] == str(vs[0]):
            import shutil
            shutil.rmtree(vs[0])
            vs[0].symlink_to(outside)
        return why

    monkeypatch.setattr(mod, "recheck", swap)
    code = run(box, "--execute")
    assert (outside / "keep").exists()
    assert code in (0, 3)


def test_ancestor_swapped_for_a_symlink_fails_safe(box, capsys, tmp_path):
    vs = series(box, list(range(30, 22, -1)))
    plugin_dir = vs[0].parent
    outside = tmp_path / "outside-plugin"
    plugin_dir.rename(outside)
    plugin_dir.symlink_to(outside)
    item = {"kind": "cache", "home": str(box["home"]), "uid": os.getuid(), "path": str(vs[0]),
            "bytes": 1, "oldest_proc": OLDEST}
    with pytest.raises(OSError):
        mod.remove(str(box["plugins"]), item["path"])
    assert (outside / vs[0].name).exists()


def test_over_a_limit_aborts_and_deletes_nothing(box, capsys):
    vs = series(box, list(range(30, 18, -1)))
    assert run(box, "--execute", "--max-items", "3") == 1
    assert "ABORT" in capsys.readouterr().out
    assert all(p.exists() for p in vs)


def test_dry_run_over_a_limit_exits_0_and_says_so(box, capsys):
    series(box, list(range(30, 18, -1)))
    assert run(box, "--max-items", "3") == 0
    assert "would abort" in capsys.readouterr().out


def test_manifest_failure_aborts_before_any_delete(box, capsys):
    vs = series(box, list(range(30, 18, -1)))
    box["logs"].write_text("not a folder")
    assert run(box, "--execute") == 1
    assert "cannot write the manifest" in capsys.readouterr().out
    assert all(p.exists() for p in vs)


def test_failed_delete_exits_3(box, capsys, monkeypatch):
    series(box, list(range(30, 22, -1)))

    def boom(root, path):
        raise OSError("disk says no")

    monkeypatch.setattr(mod, "remove", boom)
    assert run(box, "--execute") == 3
    assert "FAILED" in capsys.readouterr().out


def test_interrupt_stops_the_run(box, capsys, monkeypatch):
    vs = series(box, list(range(30, 22, -1)))

    def stop(root, path):
        raise KeyboardInterrupt("signal 15")

    monkeypatch.setattr(mod, "remove", stop)
    assert run(box, "--execute") == 3
    out = capsys.readouterr().out
    assert "INTERRUPTED" in out
    assert all(p.exists() for p in vs)


def test_process_read_failure_aborts(box, capsys, monkeypatch):
    series(box, list(range(30, 22, -1)))

    def bad():
        raise mod.Abort("this process could not read its own /proc entry")

    monkeypatch.setattr(mod, "live_references", bad)
    assert run(box, "--execute") == 1
    assert "ABORT" in capsys.readouterr().out


@pytest.mark.parametrize("args", [["--execute", "--list"], ["--max-items", "-1"]])
def test_usage_errors(box, capsys, args):
    assert run(box, *args) == 2


def test_real_home_needs_root(capsys):
    if os.geteuid() == 0:
        pytest.skip("runs as root")
    assert mod.main(["--home-root", "/home"]) == 2
    assert "run as root" in capsys.readouterr().out


def test_help_runs():
    result = subprocess.run([sys.executable, "-I", SCRIPT, "--help"], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and "Exit codes" in result.stdout


# --- the real process readers (positive controls) -----------------------------


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_real_live_references_sees_a_child_cwd(tmp_path):
    folder = tmp_path / "plugin-version-live"
    folder.mkdir()
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], cwd=folder)
    try:
        time.sleep(0.3)
        assert mod.is_named(str(folder), mod.live_references())
    finally:
        child.kill()
        child.wait()


@pytest.mark.skipif(not os.path.isdir("/proc/self"), reason="needs /proc")
def test_real_claude_starts_sees_a_claude_named_process(tmp_path):
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "claude-fixture"])
    try:
        time.sleep(0.3)
        starts = mod.claude_starts()
        assert os.getuid() in starts
        assert starts[os.getuid()] <= time.time() + 1
    finally:
        child.kill()
        child.wait()


# --- review fixes (2026-11-24) -------------------------------------------------


def test_claude_folder_swapped_for_a_symlink_above_the_plugins_root_is_refused(box, tmp_path):
    vs = series(box, list(range(30, 22, -1)))
    outside = tmp_path / "outside"
    outside.mkdir()
    (box["home"] / ".claude").rename(outside / ".claude")
    (box["home"] / ".claude").symlink_to(outside / ".claude")
    with pytest.raises(OSError):
        mod.remove(str(box["plugins"]), str(vs[0]))
    assert (outside / ".claude" / "plugins" / "cache" / "my-marketplace" / "my-plugin" / vs[0].name).exists()


def test_remove_refuses_a_path_outside_its_root(box, tmp_path):
    other = tmp_path / "elsewhere"
    other.mkdir()
    with pytest.raises(OSError):
        mod.remove(str(box["plugins"]), str(other))
    with pytest.raises(OSError):
        mod.remove(str(box["plugins"]), str(box["plugins"]) + "/cache/../../x")
    assert other.exists()


def test_mount_under_a_version_keeps_it(box, capsys, monkeypatch):
    vs = series(box, list(range(30, 22, -1)))
    monkeypatch.setattr(mod, "mount_points", lambda: ["/", f"{vs[0]}/skills"])
    assert run(box, "--execute") == 0
    assert vs[0].exists() and not vs[1].exists()


def test_keep_rule_is_applied_again_at_delete_time(box, capsys, monkeypatch):
    vs = series(box, list(range(30, 22, -1)))  # plan v00..v02
    import shutil
    done = {"n": 0}

    def mounts():
        if not done["n"]:  # another process removes the 3 newest versions mid-run
            for p in vs[-3:]:
                shutil.rmtree(p)
            done["n"] = 1
        return ["/"]

    monkeypatch.setattr(mod, "mount_points", mounts)
    assert run(box, "--execute") == 0
    assert all(p.exists() for p in vs[:5])  # now the newest 5: all kept


def test_unlistable_folder_aborts_instead_of_an_empty_plan(box, capsys):
    if os.geteuid() == 0:
        pytest.skip("root ignores file permissions")
    series(box, list(range(30, 22, -1)))
    market = box["plugins"] / "cache" / "my-marketplace"
    market.chmod(0)
    try:
        assert run(box, "--list") == 1
        assert "ABORT" in capsys.readouterr().err
    finally:
        market.chmod(0o755)


def test_strict_read_failure_aborts_but_a_finished_process_does_not(monkeypatch):
    monkeypatch.setattr(mod, "strict", lambda: True)
    with pytest.raises(mod.Abort):
        mod._failed("/proc/1/environ", PermissionError(13, "denied"))
    mod._failed("/proc/1/environ", FileNotFoundError(2, "gone"))


def test_strict_live_references_aborts_on_an_unreadable_process(monkeypatch):
    monkeypatch.setattr(mod, "strict", lambda: True)
    real = os.readlink

    def deny(path, *a, **k):
        if path.endswith("/cwd") and not path.startswith(f"/proc/{os.getpid()}/"):
            raise PermissionError(13, "denied", path)
        return real(path, *a, **k)

    monkeypatch.setattr(mod.os, "readlink", deny)
    with pytest.raises(mod.Abort):
        mod.live_references()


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


def test_unreadable_entry_does_not_drop_out_of_the_keep_set(box, monkeypatch):
    vs = series(box, list(range(30, 22, -1)))
    real = os.lstat

    def deny(path, *a, **k):
        if str(path) == str(vs[7]):
            raise PermissionError(13, "denied", path)
        return real(path, *a, **k)

    monkeypatch.setattr(mod.os, "lstat", deny)
    with pytest.raises(OSError):
        list(mod.real_dirs(str(vs[0].parent)))


def test_a_process_reaped_during_the_read_does_not_abort(monkeypatch):
    monkeypatch.setattr(mod, "strict", lambda: True)
    mod._failed("/proc/999999999/cwd", PermissionError(13, "denied"))  # no such process: ignored
    with pytest.raises(mod.Abort):
        mod._failed(f"/proc/{os.getpid()}/cwd", PermissionError(13, "denied"))
