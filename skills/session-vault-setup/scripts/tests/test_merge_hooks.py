"""Tests for lib/merge-hooks.py: idempotent add, preserve existing, clean remove."""

import json
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
MH = os.path.join(HERE, "..", "lib", "merge-hooks.py")
PH = "/x/bq-log-prompt.sh"
RH = "/x/bq-log-response.sh"


def _run(args):
    return subprocess.run([sys.executable, MH] + args, capture_output=True, text=True)


def _cmds(d, event):
    return [h["command"] for g in d.get("hooks", {}).get(event, []) for h in g.get("hooks", [])]


def test_add_preserves_existing(tmp_path):
    s = tmp_path / "settings.json"
    s.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": "AC"}]}]}}))
    _run(["--settings", str(s), "--prompt-hook", PH, "--response-hook", RH])
    d = json.loads(s.read_text())
    assert "AC" in _cmds(d, "Stop")
    assert RH in _cmds(d, "Stop")
    assert PH in _cmds(d, "UserPromptSubmit")


def test_add_idempotent(tmp_path):
    s = tmp_path / "settings.json"
    s.write_text("{}")
    _run(["--settings", str(s), "--prompt-hook", PH, "--response-hook", RH])
    _run(["--settings", str(s), "--prompt-hook", PH, "--response-hook", RH])
    d = json.loads(s.read_text())
    assert _cmds(d, "UserPromptSubmit").count(PH) == 1
    assert _cmds(d, "Stop").count(RH) == 1


def test_remove_takes_ours_out(tmp_path):
    s = tmp_path / "settings.json"
    s.write_text("{}")
    _run(["--settings", str(s), "--prompt-hook", PH, "--response-hook", RH])
    _run(["--settings", str(s), "--prompt-hook", PH, "--response-hook", RH, "--remove"])
    d = json.loads(s.read_text())
    assert PH not in _cmds(d, "UserPromptSubmit")
    assert RH not in _cmds(d, "Stop")


def test_remove_preserves_other(tmp_path):
    s = tmp_path / "settings.json"
    s.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "AC"},
        {"type": "command", "command": RH},
    ]}]}}))
    _run(["--settings", str(s), "--prompt-hook", PH, "--response-hook", RH, "--remove"])
    d = json.loads(s.read_text())
    assert "AC" in _cmds(d, "Stop")
    assert RH not in _cmds(d, "Stop")


def test_backup_written(tmp_path):
    s = tmp_path / "settings.json"
    s.write_text(json.dumps({"hooks": {}}))
    _run(["--settings", str(s), "--prompt-hook", PH, "--response-hook", RH])
    assert (tmp_path / "settings.json.bak").exists()


# --- Windows: hooks wrapped as "<bash.exe>" "<script>" ---

GB = "C:/Program Files/Git/bin/bash.exe"
WIN_PH = "/c/Users/you/.claude/session-vault/bq-log-prompt.sh"
WIN_RH = "/c/Users/you/.claude/session-vault/bq-log-response.sh"
WRAPPED_PH = '"%s" "C:/Users/you/.claude/session-vault/bq-log-prompt.sh"' % GB
WRAPPED_RH = '"%s" "C:/Users/you/.claude/session-vault/bq-log-response.sh"' % GB


def _wrapped_settings(s):
    s.write_text(json.dumps({"hooks": {
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": WRAPPED_PH}]}],
        "Stop": [{"hooks": [{"type": "command", "command": WRAPPED_RH}]}],
    }}))


def test_bare_rerun_does_not_duplicate_wrapped_hooks(tmp_path):
    s = tmp_path / "settings.json"
    _wrapped_settings(s)
    r = _run(["--settings", str(s), "--prompt-hook", WIN_PH, "--response-hook", WIN_RH])
    assert r.stdout.strip() == "no change"
    d = json.loads(s.read_text())
    assert _cmds(d, "UserPromptSubmit") == [WRAPPED_PH]
    assert _cmds(d, "Stop") == [WRAPPED_RH]


def test_bash_exe_writes_wrapped_form(tmp_path):
    s = tmp_path / "settings.json"
    s.write_text("{}")
    _run(["--settings", str(s), "--prompt-hook", WIN_PH, "--response-hook", WIN_RH,
          "--bash-exe", r"C:\Program Files\Git\bin\bash.exe"])
    d = json.loads(s.read_text())
    assert _cmds(d, "UserPromptSubmit") == [WRAPPED_PH]
    assert _cmds(d, "Stop") == [WRAPPED_RH]


def test_bash_exe_rerun_is_idempotent(tmp_path):
    s = tmp_path / "settings.json"
    s.write_text("{}")
    args = ["--settings", str(s), "--prompt-hook", WIN_PH, "--response-hook", WIN_RH,
            "--bash-exe", GB]
    _run(args)
    r = _run(args)
    assert r.stdout.strip() == "no change"


def test_bash_exe_upgrades_bare_hook_in_place(tmp_path):
    s = tmp_path / "settings.json"
    s.write_text("{}")
    _run(["--settings", str(s), "--prompt-hook", WIN_PH, "--response-hook", WIN_RH])
    r = _run(["--settings", str(s), "--prompt-hook", WIN_PH, "--response-hook", WIN_RH,
              "--bash-exe", GB])
    assert r.stdout.startswith("updated")
    d = json.loads(s.read_text())
    assert _cmds(d, "UserPromptSubmit") == [WRAPPED_PH]
    assert _cmds(d, "Stop") == [WRAPPED_RH]


def test_match_ignores_slash_direction_and_drive_case(tmp_path):
    s = tmp_path / "settings.json"
    _wrapped_settings(s)
    r = _run(["--settings", str(s),
              "--prompt-hook", r"c:\users\you\.claude\session-vault\bq-log-prompt.sh",
              "--response-hook", r"C:\Users\you\.claude\session-vault\bq-log-response.sh"])
    assert r.stdout.strip() == "no change"


def test_remove_takes_wrapped_hooks_out(tmp_path):
    s = tmp_path / "settings.json"
    _wrapped_settings(s)
    _run(["--settings", str(s), "--prompt-hook", WIN_PH, "--response-hook", WIN_RH, "--remove"])
    d = json.loads(s.read_text())
    assert _cmds(d, "UserPromptSubmit") == []
    assert _cmds(d, "Stop") == []


def test_bash_wrapper_of_another_script_is_not_ours(tmp_path):
    s = tmp_path / "settings.json"
    other = '"%s" "C:/Users/you/hooks/auto-commit.sh"' % GB
    s.write_text(json.dumps({"hooks": {"Stop": [{"hooks": [{"type": "command", "command": other}]}]}}))
    _run(["--settings", str(s), "--prompt-hook", WIN_PH, "--response-hook", WIN_RH, "--remove"])
    _run(["--settings", str(s), "--prompt-hook", WIN_PH, "--response-hook", WIN_RH])
    d = json.loads(s.read_text())
    assert _cmds(d, "Stop") == [other, WIN_RH]


def test_non_cp1252_settings_loads_and_survives(tmp_path):
    """settings.json with U+201D (UTF-8 bytes E2 80 9D; 0x9d is undefined in cp1252) and an emoji
    must load and be written back intact even when python's default encoding is not UTF-8
    (Windows: 'charmap' codec can't decode byte 0x9d)."""
    s = tmp_path / "settings.json"
    s.write_bytes(json.dumps({"note": "say “hi” \U0001F389"}, ensure_ascii=False).encode("utf-8"))
    env = dict(os.environ, PYTHONUTF8="0", LC_ALL="C", PYTHONCOERCECLOCALE="0")
    env.pop("PYTHONIOENCODING", None)
    r = subprocess.run([sys.executable, MH, "--settings", str(s), "--prompt-hook", PH, "--response-hook", RH],
                       capture_output=True, text=True, env=env)
    assert r.returncode == 0, r.stderr
    d = json.loads(s.read_text(encoding="utf-8"))
    assert d["note"] == "say “hi” \U0001F389"
    assert PH in _cmds(d, "UserPromptSubmit")
