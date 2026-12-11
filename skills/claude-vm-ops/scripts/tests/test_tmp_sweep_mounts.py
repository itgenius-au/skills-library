"""Cross-platform tests for bind-mount rejection in tmp_sweep.py."""
import importlib.util
import os
import time
from pathlib import Path

import pytest

SCRIPT = str(Path(__file__).resolve().parents[1] / "tmp_sweep.py")
OLD = time.time() - 30 * 86400

_spec = importlib.util.spec_from_file_location("tmp_sweep_mounts", SCRIPT)
sweep_mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sweep_mod)


def _make_old_tree(path):
    path = Path(path)
    path.mkdir(parents=True)
    f = path / "f"
    f.write_text("keep-me")
    os.utime(f, (OLD, OLD))
    os.utime(path, (OLD, OLD))
    return path


def test_mount_points_decodes_octal_escapes(tmp_path, monkeypatch):
    mi = tmp_path / "mountinfo"
    mi.write_text(
        "1 0 8:1 / / rw,relatime - ext4 /dev/sda1 rw\n"
        r"2 1 8:1 /src /tmp/bind\040dir rw - ext4 /dev/sda1 rw" + "\n"
    )
    monkeypatch.setattr(sweep_mod, "MOUNTINFO_PATH", str(mi))
    mounts = sweep_mod.mount_points()
    assert "/tmp/bind dir" in mounts


def test_build_plan_keeps_tree_containing_same_dev_bind_mount(tmp_path, monkeypatch):
    monkeypatch.setattr(sweep_mod, "USE_CTIME", False)
    root = tmp_path / "root"
    cand = _make_old_tree(root / "old-dir")
    bind_sub = _make_old_tree(cand / "mounted")
    other = _make_old_tree(root / "plain-old")
    os.utime(cand, (OLD, OLD))

    mi = tmp_path / "mountinfo"
    mi.write_text(f"10 1 8:1 /some/src {bind_sub} rw - ext4 /dev/sda1 rw\n")
    monkeypatch.setattr(sweep_mod, "MOUNTINFO_PATH", str(mi))

    device = os.lstat(root).st_dev
    plan, kept, _ = sweep_mod.build_plan(str(root), device, "")
    assert [i["path"] for i in plan] == [str(other)]
    assert kept["other"] == 1


class _ListRecorder:
    def __init__(self):
        self.ok = True
        self.items = []

    def __call__(self, line):
        self.items.append(line)


def test_run_deletes_skips_if_bind_mount_appears_before_delete(tmp_path, monkeypatch):
    monkeypatch.setattr(sweep_mod, "USE_CTIME", False)
    monkeypatch.setattr(sweep_mod, "live_references", lambda: "")
    root = tmp_path / "root"
    cand = _make_old_tree(root / "old-dir")
    bind_sub = _make_old_tree(cand / "mounted")
    os.utime(cand, (OLD, OLD))

    mi = tmp_path / "mountinfo"
    mi.write_text(f"10 1 8:1 /some/src {bind_sub} rw - ext4 /dev/sda1 rw\n")
    monkeypatch.setattr(sweep_mod, "MOUNTINFO_PATH", str(mi))

    device = os.lstat(root).st_dev
    rec = _ListRecorder()
    plan = [{"path": str(cand), "bytes": 1, "kind": "other", "days": 7}]
    done, skipped, failed, _ = sweep_mod.run_deletes(str(root), plan, device, rec)
    assert (done, skipped, failed) == (0, 1, 0)
    assert (bind_sub / "f").exists()
    assert rec.items == [{"path": str(cand), "result": "kept"}]


def test_run_deletes_aborts_when_mountinfo_unreadable(tmp_path, monkeypatch):
    monkeypatch.setattr(sweep_mod, "USE_CTIME", False)
    monkeypatch.setattr(sweep_mod, "live_references", lambda: "")
    root = tmp_path / "root"
    cand = _make_old_tree(root / "old-dir")
    monkeypatch.setattr(sweep_mod, "MOUNTINFO_PATH", str(tmp_path / "missing-mountinfo"))

    device = os.lstat(root).st_dev
    rec = _ListRecorder()
    plan = [{"path": str(cand), "bytes": 1, "kind": "other", "days": 7}]
    done, skipped, failed, _ = sweep_mod.run_deletes(str(root), plan, device, rec)
    assert (done, skipped, failed) == (0, 0, 1)
    assert (cand / "f").exists()
