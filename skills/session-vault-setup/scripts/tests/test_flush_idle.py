"""vault-flush-offsets.py judges "idle" by the newest timed record, not the file time.

A parked session gets periodic appends of untimed metadata records (last-prompt,
session-owner, ...). They keep the file time fresh, so a file-time idle test never
flushes the session's unlogged tail.
"""

import importlib.util
import json
import os
import subprocess
import time
from datetime import datetime, timezone

import pytest

SCRIPT = os.path.join(os.path.dirname(__file__), "..", "vault-flush-offsets.py")
HOUR = 3600


@pytest.fixture(scope="module")
def flush(tmp_path_factory):
    """Load the script as a module. It exits at import unless the vault is enabled,
    so point it at an enabled scratch config, and undo its CLOUDSDK_CONFIG write."""
    cfg = tmp_path_factory.mktemp("cfg") / "cfg.json"
    cfg.write_text(json.dumps({"gcp": {"personal_project": "example-project"},
                               "logging": {"enabled": True}}))
    saved = {k: os.environ.get(k) for k in ("SESSION_VAULT_CONFIG", "CLOUDSDK_CONFIG")}
    os.environ["SESSION_VAULT_CONFIG"] = str(cfg)
    try:
        spec = importlib.util.spec_from_file_location("vault_flush_offsets", SCRIPT)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return mod


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _timed(kind, epoch):
    return json.dumps({"type": kind, "timestamp": _iso(epoch), "message": {"content": "x"}})


def _untimed(kind):
    return json.dumps({"type": kind, "sessionId": "s"})


def _setup(tmp_path, sid, lines, mtime, offset=1):
    proj = tmp_path / "projects" / "-home-x"
    proj.mkdir(parents=True, exist_ok=True)
    offsets = tmp_path / "offsets"
    offsets.mkdir(exist_ok=True)
    t = proj / f"{sid}.jsonl"
    t.write_text("".join(line + "\n" for line in lines))
    os.utime(t, (mtime, mtime))
    (offsets / sid).write_text(str(offset))
    return offsets, {sid: t}


def test_parked_session_with_fresh_file_time_is_flushed(flush, tmp_path):
    now = time.time()
    lines = [_timed("user", now - 5 * HOUR), _timed("assistant", now - 5 * HOUR + 60),
             _untimed("last-prompt"), _untimed("session-owner")]
    offsets, idx = _setup(tmp_path, "parked", lines, mtime=now - 60)
    lags = flush.find_lagging(offsets, idx, now, 1.0)
    assert [lag.sid for lag in lags] == ["parked"]
    assert 4.9 < lags[0].idle_h < 5.1
    # The pre-run race guard still compares the FILE time.
    assert lags[0].mtime == idx["parked"].stat().st_mtime


def test_recent_timed_record_is_not_idle(flush, tmp_path):
    """The LAST timed record decides, not the first, and not the (stale) file time."""
    now = time.time()
    lines = [_timed("user", now - 8 * HOUR), _timed("assistant", now - 5 * 60),
             _untimed("last-prompt")]
    offsets, idx = _setup(tmp_path, "live", lines, mtime=now - 9 * HOUR)
    assert flush.find_lagging(offsets, idx, now, 1.0) == []


def test_unterminated_last_line_is_read(flush, tmp_path):
    now = time.time()
    offsets, idx = _setup(tmp_path, "tail", [_timed("user", now - 8 * HOUR)],
                          mtime=now - 9 * HOUR, offset=0)
    with open(idx["tail"], "a") as fh:
        fh.write(_timed("assistant", now - 5 * 60))  # no trailing newline
    os.utime(idx["tail"], (now - 9 * HOUR, now - 9 * HOUR))
    assert flush.newest_record_time(idx["tail"]) == pytest.approx(now - 5 * 60, abs=1)
    assert flush.find_lagging(offsets, idx, now, 1.0) == []


def test_empty_transcript_has_no_record_time(flush, tmp_path):
    t = tmp_path / "empty.jsonl"
    t.write_bytes(b"")
    assert flush.newest_record_time(t) is None


def test_no_timed_record_falls_back_to_file_time(flush, tmp_path):
    now = time.time()
    lines = [_untimed("last-prompt"), _untimed("session-owner")]
    offsets, idx = _setup(tmp_path, "old", lines, mtime=now - 5 * HOUR)
    assert [lag.sid for lag in flush.find_lagging(offsets, idx, now, 1.0)] == ["old"]
    offsets2, idx2 = _setup(tmp_path / "b", "fresh", lines, mtime=now - 60)
    assert flush.find_lagging(offsets2, idx2, now, 1.0) == []


def test_unparseable_tail_lines_are_skipped(flush, tmp_path):
    now = time.time()
    lines = [_timed("assistant", now - 3 * HOUR), '{"timestamp": "2026-11-18T1', '["timestamp"]',
             '{"timestamp": "2026-99-99T00:00:00Z"}', '{"timestamp": "garbage"}',
             _untimed("last-prompt")]
    offsets, idx = _setup(tmp_path, "messy", lines, mtime=now - 60)
    lags = flush.find_lagging(offsets, idx, now, 1.0)
    assert [lag.sid for lag in lags] == ["messy"]
    assert 2.9 < lags[0].idle_h < 3.1


def test_nested_or_non_string_timestamp_is_ignored(flush, tmp_path):
    now = time.time()
    nested = json.dumps({"type": "file-history-snapshot",
                         "snapshot": {"timestamp": _iso(now - 60)}})
    numeric = json.dumps({"type": "x", "timestamp": now - 60})
    lines = [_timed("assistant", now - 4 * HOUR), nested, numeric]
    offsets, idx = _setup(tmp_path, "nested", lines, mtime=now - 60)
    lags = flush.find_lagging(offsets, idx, now, 1.0)
    assert [lag.sid for lag in lags] == ["nested"]
    assert 3.9 < lags[0].idle_h < 4.1


def test_naive_timestamp_is_read_as_utc(flush, tmp_path, monkeypatch):
    monkeypatch.setenv("TZ", "Australia/Sydney")
    time.tzset()
    try:
        now = time.time()
        naive = _iso(now - 10 * 60)[:-1]  # no Z: 10 minutes ago in UTC
        lines = [json.dumps({"type": "assistant", "timestamp": naive})]
        offsets, idx = _setup(tmp_path, "naive", lines, mtime=now - 60, offset=0)
        assert flush.find_lagging(offsets, idx, now, 1.0) == []
    finally:
        monkeypatch.undo()
        time.tzset()


def test_future_timestamp_is_skipped(flush, tmp_path):
    now = time.time()
    lines = [_timed("assistant", now + 2 * HOUR), _untimed("last-prompt")]
    offsets, idx = _setup(tmp_path, "future", lines, mtime=now - 5 * HOUR)
    assert flush.find_lagging(offsets, idx, now, 1.0) == []


def test_timed_record_far_behind_untimed_padding_is_found(flush, tmp_path):
    """Weeks of untimed touches can push the last timed record far from the end. The scan
    goes back to the file start, so the fresh file time is never used while a timed record
    exists (approved wording: file time only when no timed record exists)."""
    now = time.time()
    pad = _untimed("cost-state")[:-1] + ', "blob": "' + "y" * 4000 + '"}'
    big_timed = json.dumps({"type": "assistant", "timestamp": _iso(now - 9 * HOUR),
                            "message": {"content": "z" * 3_000_000}})
    lines = [big_timed] + [pad] * 1500  # about 6 MB of untimed lines after a 3 MB timed line
    offsets, idx = _setup(tmp_path, "deep", lines, mtime=now - 60)
    lags = flush.find_lagging(offsets, idx, now, 1.0)
    assert [lag.sid for lag in lags] == ["deep"]
    assert 8.9 < lags[0].idle_h < 9.1


def test_caught_up_session_is_not_listed(flush, tmp_path):
    now = time.time()
    lines = [_timed("user", now - 5 * HOUR), _untimed("last-prompt")]
    offsets, idx = _setup(tmp_path, "done", lines, mtime=now - 60, offset=2)
    assert flush.find_lagging(offsets, idx, now, 1.0) == []


def _lag_for_hook(flush, tmp_path, sid="grouped", line_count=7, offset=1):
    now = time.time()
    lines = [_timed("assistant", now - 5 * HOUR)] * line_count
    offsets, idx = _setup(tmp_path, sid, lines, mtime=now - 4 * HOUR, offset=offset)
    transcript = idx[sid]
    return offsets, flush.Lag(
        sid, offset, line_count, 4.0, transcript, transcript.stat().st_mtime
    )


def test_flush_repeats_hook_until_grouped_offset_reaches_line_count(
    flush, tmp_path, monkeypatch
):
    offsets, lag = _lag_for_hook(flush, tmp_path)
    calls = tmp_path / "calls"
    hook = tmp_path / "advance-hook.py"
    hook.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, pathlib, sys\n"
        "json.load(sys.stdin)\n"
        "offset = pathlib.Path(os.environ['TEST_OFFSET'])\n"
        "calls = pathlib.Path(os.environ['TEST_CALLS'])\n"
        "calls.write_text(str(int(calls.read_text() or '0') + 1))\n"
        "current = int(offset.read_text())\n"
        "offset.write_text(str(min(current + 2, int(os.environ['TEST_LINES']))))\n"
    )
    hook.chmod(0o755)
    calls.write_text("0")
    monkeypatch.setenv("TEST_OFFSET", str(offsets / lag.sid))
    monkeypatch.setenv("TEST_CALLS", str(calls))
    monkeypatch.setenv("TEST_LINES", str(lag.lines))

    assert flush.flush_session(hook, offsets, lag) == "flushed"
    assert (offsets / lag.sid).read_text() == str(lag.lines)
    assert calls.read_text() == "3"


def test_flush_stops_after_one_hook_call_when_offset_does_not_move(
    flush, tmp_path, monkeypatch
):
    offsets, lag = _lag_for_hook(flush, tmp_path, sid="stuck")
    calls = tmp_path / "calls"
    hook = tmp_path / "stuck-hook.py"
    hook.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, pathlib, sys\n"
        "json.load(sys.stdin)\n"
        "calls = pathlib.Path(os.environ['TEST_CALLS'])\n"
        "calls.write_text(str(int(calls.read_text() or '0') + 1))\n"
    )
    hook.chmod(0o755)
    calls.write_text("0")
    monkeypatch.setenv("TEST_CALLS", str(calls))

    status = flush.flush_session(hook, offsets, lag)

    assert status.startswith("failed:")
    assert calls.read_text() == "1"


# --- Windows: the hook is a .sh, which Windows cannot exec directly (WinError 193) ---

def test_hook_command_runs_through_bash_on_windows(flush):
    hook = flush.Path("C:/Users/you/.claude/session-vault/bq-log-response.sh")
    found = r"C:\Program Files\Git\usr\bin\bash.exe"
    cmd = flush.hook_command(hook, platform="win32", which=lambda name: found)
    assert cmd == [found, str(hook)]


def test_hook_command_falls_back_to_git_bash_when_bash_not_on_path(flush):
    hook = flush.Path("C:/x/bq-log-response.sh")
    cmd = flush.hook_command(hook, platform="win32", which=lambda name: None)
    assert cmd == [r"C:\Program Files\Git\bin\bash.exe", str(hook)]


@pytest.mark.parametrize("wsl", [r"C:\WINDOWS\system32\bash.exe",
                                 r"C:\Users\x\AppData\Local\Microsoft\WindowsApps\bash.exe"])
def test_hook_command_skips_wsl_and_store_bash(flush, wsl):
    cmd = flush.hook_command(flush.Path("C:/x/h.sh"), platform="win32", which=lambda name: wsl)
    assert cmd[0] == r"C:\Program Files\Git\bin\bash.exe"


def test_hook_command_execs_hook_directly_off_windows(flush):
    hook = flush.Path("/home/x/.claude/session-vault/bq-log-response.sh")
    for platform in ("linux", "darwin"):
        assert flush.hook_command(hook, platform=platform) == [str(hook)]


class _FakeProc:
    pid = 12345

    def __init__(self):
        self.killed = []

    def kill(self):
        self.killed.append(True)


def test_kill_hook_uses_proc_kill_without_killpg(flush, monkeypatch):
    """A non-Windows host without os.killpg: the timeout path must not raise AttributeError."""
    monkeypatch.delattr(flush.os, "killpg", raising=False)
    proc = _FakeProc()
    flush.kill_hook(proc, platform="linux")
    assert proc.killed == [True]


class _FakeRun:
    """Stands in for subprocess.run; records each command and returns a set exit code."""

    def __init__(self, returncode=0, raises=None):
        self.calls = []
        self.returncode = returncode
        self.raises = raises

    def __call__(self, cmd, **kwargs):
        self.calls.append(cmd)
        if self.raises is not None:
            raise self.raises
        return subprocess.CompletedProcess(cmd, self.returncode)


def test_kill_hook_on_windows_stops_the_whole_tree(flush, monkeypatch):
    """Windows: proc.kill() stops only bash.exe, and the bq grandchild can still land its rows
    while the offset never moves (duplicates on the next flush). taskkill /T stops the tree."""
    run = _FakeRun(returncode=0)
    monkeypatch.setattr(flush.subprocess, "run", run)
    proc = _FakeProc()
    flush.kill_hook(proc, platform="win32")
    assert len(run.calls) == 1
    cmd = run.calls[0]
    assert cmd[0].lower().endswith("taskkill") or cmd[0].lower().endswith("taskkill.exe")
    assert "/T" in cmd and "/F" in cmd
    assert cmd[cmd.index("/PID") + 1] == "12345"
    assert proc.killed == []


@pytest.mark.parametrize("make_run", [lambda: _FakeRun(returncode=1),
                                      lambda: _FakeRun(raises=OSError("taskkill missing"))])
def test_kill_hook_on_windows_falls_back_to_proc_kill(flush, monkeypatch, make_run):
    run = make_run()
    monkeypatch.setattr(flush.subprocess, "run", run)
    monkeypatch.setattr(flush.os, "killpg", lambda *a: pytest.fail("killpg on win32"),
                        raising=False)
    proc = _FakeProc()
    flush.kill_hook(proc, platform="win32")
    assert len(run.calls) == 1
    assert proc.killed == [True]


def test_kill_hook_on_windows_never_calls_killpg(flush, monkeypatch):
    """Even where os.killpg exists (a test host), the win32 path must use taskkill."""
    monkeypatch.setattr(flush.os, "killpg", lambda *a: pytest.fail("killpg on win32"),
                        raising=False)
    monkeypatch.setattr(flush.subprocess, "run", _FakeRun(returncode=0))
    flush.kill_hook(_FakeProc(), platform="win32")
