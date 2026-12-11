import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "claude_session_rename.py"
SID = "11111111-1111-4111-8111-111111111111"
REAL_FOLDER = "-work-tree-one"
STUB_FOLDER = "-work-parent"


@pytest.fixture
def mod():
    spec = importlib.util.spec_from_file_location("claude_session_rename", SCRIPT)
    m = importlib.util.module_from_spec(spec)
    sys.modules["claude_session_rename"] = m
    spec.loader.exec_module(m)
    yield m
    sys.modules.pop("claude_session_rename", None)


def write(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records))


def titles(path):
    out = []
    for line in path.read_text().splitlines():
        rec = json.loads(line)
        if rec.get("type") == "custom-title":
            out.append(rec["customTitle"])
    return out


@pytest.fixture
def tree(tmp_path):
    projects = tmp_path / "projects"
    real = projects / REAL_FOLDER / f"{SID}.jsonl"
    write(real, [
        {"type": "user", "cwd": "/work/tree/one", "message": "hi"},
        {"type": "assistant", "message": "hello"},
    ])
    stub = projects / STUB_FOLDER / f"{SID}.jsonl"
    write(stub, [{"type": "custom-title", "sessionId": SID, "customTitle": "Stray"}])
    return projects, real, stub


def run(mod, projects, *args):
    return mod.main(["--projects-dir", str(projects), *args])


def test_rename_lands_in_folder_with_transcript(mod, tree, capsys):
    projects, real, stub = tree
    assert run(mod, projects, SID, "New Title") == 0
    assert titles(real) == ["New Title"]
    assert titles(stub) == ["Stray"]  # the stub is not touched
    assert "renamed" in capsys.readouterr().out


def test_stub_detected_as_orphan(mod, tree, capsys):
    projects, real, stub = tree
    assert run(mod, projects, "--list-orphans") == 0
    out = capsys.readouterr().out
    assert SID in out and '"Stray"' in out and REAL_FOLDER in out


def test_real_transcript_is_not_an_orphan(mod, tmp_path, capsys):
    projects = tmp_path / "p"
    write(projects / REAL_FOLDER / f"{SID}.jsonl", [{"type": "user"}, {"type": "custom-title", "customTitle": "T"}])
    assert run(mod, projects, "--list-orphans") == 0
    assert "no orphaned title stubs" in capsys.readouterr().out


def test_repair_reattaches_title_and_archives_stub(mod, tree):
    projects, real, stub = tree
    assert run(mod, projects, "--repair-orphans", "--apply") == 0
    assert titles(real) == ["Stray"]
    assert not stub.exists()
    archived = projects / "_orphaned-title-stubs" / STUB_FOLDER / f"{SID}.jsonl"
    assert archived.exists()
    assert titles(archived) == ["Stray"]  # archived, not deleted


def test_repair_dry_run_writes_nothing(mod, tree, capsys):
    projects, real, stub = tree
    before_real, before_stub = real.read_text(), stub.read_text()
    assert run(mod, projects, "--repair-orphans") == 0
    assert real.read_text() == before_real
    assert stub.read_text() == before_stub
    assert not (projects / "_orphaned-title-stubs").exists()
    assert "dry run" in capsys.readouterr().out


def test_repair_leaves_stub_with_no_transcript(mod, tmp_path, capsys):
    projects = tmp_path / "p"
    stub = projects / STUB_FOLDER / f"{SID}.jsonl"
    write(stub, [{"type": "custom-title", "customTitle": "Lonely"}])
    assert run(mod, projects, "--repair-orphans", "--apply") == 0
    assert stub.exists()
    assert "NO real transcript" in capsys.readouterr().out


def test_second_archive_does_not_overwrite_first(mod, tree):
    projects, real, stub = tree
    old = projects / "_orphaned-title-stubs" / STUB_FOLDER / f"{SID}.jsonl"
    write(old, [{"type": "custom-title", "customTitle": "Older"}])
    assert run(mod, projects, "--repair-orphans", "--apply") == 0
    assert titles(old) == ["Older"]
    assert (old.parent / f"{SID}.1.jsonl").exists()


def test_unknown_session_exits_nonzero_with_message(mod, tree, capsys):
    projects, _, _ = tree
    code = run(mod, projects, "99999999-9999-4999-8999-999999999999", "X")
    assert code != 0
    assert "no transcript found for session 99999999" in capsys.readouterr().err


def test_stub_only_session_cannot_be_renamed(mod, tmp_path, capsys):
    projects = tmp_path / "p"
    write(projects / STUB_FOLDER / f"{SID}.jsonl", [{"type": "custom-title", "customTitle": "S"}])
    assert run(mod, projects, SID, "X") == 1
    assert "only title stubs" in capsys.readouterr().err


def test_missing_projects_dir_exits_nonzero(mod, tmp_path, capsys):
    assert run(mod, tmp_path / "nope", "--list-orphans") == 1
    assert "not found" in capsys.readouterr().err


def test_env_var_selects_projects_folder(mod, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "cfg"))
    assert mod.default_projects() == tmp_path / "cfg" / "projects"


def test_where_prints_resume_command(mod, tree, capsys):
    projects, real, _ = tree
    write(real, [
        {"type": "user", "cwd": str(real.parent)},
        {"type": "custom-title", "customTitle": "Findme"},
    ])
    assert run(mod, projects, "--where", "findme") == 0
    assert f"claude --resume {SID}" in capsys.readouterr().out


def test_repair_does_not_undo_a_newer_rename(mod, tree, capsys):
    projects, real, stub = tree
    assert run(mod, projects, SID, "Chosen") == 0
    assert run(mod, projects, "--repair-orphans", "--apply") == 0
    assert titles(real) == ["Chosen"]
    assert stub.exists()  # left in place, nothing lost
    assert "CONFLICT" in capsys.readouterr().out


# --- --self, --show, idempotence ---------------------------------------------

def test_rename_same_title_is_unchanged_and_appends_nothing(mod, tree, capsys):
    projects, real, _ = tree
    assert run(mod, projects, SID, "Same") == 0
    capsys.readouterr()
    before = real.read_text()
    assert run(mod, projects, SID, "Same") == 0
    assert capsys.readouterr().out.strip() == "unchanged"
    assert real.read_text() == before


def test_rename_back_to_older_title_still_writes(mod, tree):
    projects, real, _ = tree
    run(mod, projects, SID, "A")
    run(mod, projects, SID, "B")
    run(mod, projects, SID, "A")
    assert titles(real) == ["A", "B", "A"]


def test_self_renames_using_env(mod, tree, monkeypatch, capsys):
    projects, real, stub = tree
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    assert run(mod, projects, "--self", "worker-1 · Orchestrator") == 0
    assert titles(real) == ["worker-1 · Orchestrator"]
    assert titles(stub) == ["Stray"]
    assert "renamed" in capsys.readouterr().out


def test_self_is_idempotent(mod, tree, monkeypatch, capsys):
    projects, real, _ = tree
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    run(mod, projects, "--self", "T")
    capsys.readouterr()
    assert run(mod, projects, "--self", "T") == 0
    assert capsys.readouterr().out.strip() == "unchanged"
    assert titles(real) == ["T"]


def test_self_without_env_exits_3_and_writes_nothing(mod, tree, monkeypatch, capsys):
    projects, real, _ = tree
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    before = real.read_text()
    assert run(mod, projects, "--self", "T") == 3
    assert "skip: CLAUDE_CODE_SESSION_ID not set" in capsys.readouterr().err
    assert real.read_text() == before


def test_self_blank_env_counts_as_unset(mod, tree, monkeypatch):
    projects, _, _ = tree
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", "  ")
    assert run(mod, projects, "--self", "T") == 3


def test_self_needs_a_title(mod, tree, monkeypatch):
    projects, _, _ = tree
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    assert run(mod, projects, "--self") == 2


def test_show_prints_last_title_from_real_transcript(mod, tree, capsys):
    projects, real, _ = tree
    run(mod, projects, SID, "First")
    run(mod, projects, SID, "Second")
    capsys.readouterr()
    assert run(mod, projects, "--show", SID) == 0
    assert capsys.readouterr().out.strip() == "Second"  # not the stub's "Stray"


def test_show_untitled_prints_none(mod, tree, capsys):
    projects, _, _ = tree
    assert run(mod, projects, "--show", SID) == 0
    assert capsys.readouterr().out.strip() == "(none)"


def test_show_is_read_only(mod, tree):
    projects, real, stub = tree
    before = (real.read_text(), stub.read_text())
    run(mod, projects, "--show", SID)
    assert (real.read_text(), stub.read_text()) == before


def test_show_self(mod, tree, monkeypatch, capsys):
    projects, _, _ = tree
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    run(mod, projects, "--self", "Mine")
    capsys.readouterr()
    assert run(mod, projects, "--show", "--self") == 0
    assert capsys.readouterr().out.strip() == "Mine"


def test_show_self_without_env_exits_3(mod, tree, monkeypatch):
    projects, _, _ = tree
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    assert run(mod, projects, "--show", "--self") == 3


def test_show_unknown_session_errors(mod, tree, capsys):
    projects, _, _ = tree
    assert run(mod, projects, "--show", "99999999-9999-4999-8999-999999999999") == 1
    assert "no transcript found" in capsys.readouterr().err


def test_identity_title_round_trips_as_middle_dot(mod, tree, monkeypatch, capsys):
    projects, real, _ = tree
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", SID)
    title = "worker-1 · Orchestrator"
    assert run(mod, projects, "--self", title) == 0
    last = json.loads(real.read_text(encoding="utf-8").splitlines()[-1])
    assert last["customTitle"] == title and "·" in last["customTitle"]
    capsys.readouterr()
    assert run(mod, projects, "--show", "--self") == 0
    assert capsys.readouterr().out.strip() == title


def test_self_without_env_and_without_projects_dir_exits_3(mod, tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("CLAUDE_CODE_SESSION_ID", raising=False)
    missing = tmp_path / "no-projects-here"
    assert mod.main(["--projects-dir", str(missing), "--self", "T"]) == 3
    assert "skip: CLAUDE_CODE_SESSION_ID not set" in capsys.readouterr().err


# --- hidden title: an ai-title after the last custom-title hides the name ---

def _real_with(projects, records):
    real = projects / REAL_FOLDER / f"{SID}.jsonl"
    write(real, records)
    return real


def test_scan_marks_title_buried_by_newer_ai_title(mod, tmp_path):
    real = _real_with(tmp_path, [
        {"type": "user", "message": "hi"},
        {"type": "custom-title", "customTitle": "Name"},
        {"type": "ai-title", "aiTitle": "Auto"},
    ])
    t = mod.scan(real)
    assert t.title == "Name" and t.buried


def test_scan_not_buried_when_custom_title_is_newest(mod, tmp_path):
    real = _real_with(tmp_path, [
        {"type": "ai-title", "aiTitle": "Auto"},
        {"type": "user", "message": "hi"},
        {"type": "custom-title", "customTitle": "Name"},
    ])
    assert not mod.scan(real).buried


def test_rename_same_title_reapplies_when_buried(mod, tmp_path, capsys):
    projects = tmp_path / "projects"
    real = _real_with(projects, [
        {"type": "user", "message": "hi"},
        {"type": "custom-title", "customTitle": "Name"},
        {"type": "ai-title", "aiTitle": "Auto"},
    ])
    assert run(mod, projects, SID, "Name") == 0
    assert titles(real) == ["Name", "Name"]
    assert "re-applied" in capsys.readouterr().out
    assert not mod.scan(real).buried


def test_rename_same_title_unchanged_when_visible(mod, tmp_path, capsys):
    projects = tmp_path / "projects"
    real = _real_with(projects, [
        {"type": "user", "message": "hi"},
        {"type": "custom-title", "customTitle": "Name"},
    ])
    assert run(mod, projects, SID, "Name") == 0
    assert titles(real) == ["Name"]
    assert "unchanged" in capsys.readouterr().out


def test_heal_file_reappends_only_when_buried(mod, tmp_path):
    real = _real_with(tmp_path, [
        {"type": "user", "message": "hi"},
        {"type": "custom-title", "customTitle": "Name"},
        {"type": "ai-title", "aiTitle": "Auto"},
    ])
    assert mod.main(["--heal-file", str(real)]) == 0
    assert titles(real) == ["Name", "Name"]
    last = json.loads(real.read_text().splitlines()[-1])
    assert last["sessionId"] == SID
    assert mod.main(["--heal-file", str(real)]) == 0  # second run: now visible, no change
    assert titles(real) == ["Name", "Name"]


def test_heal_file_leaves_untitled_and_missing_alone(mod, tmp_path):
    real = _real_with(tmp_path, [
        {"type": "user", "message": "hi"},
        {"type": "ai-title", "aiTitle": "Auto"},
    ])
    before = real.read_text()
    assert mod.main(["--heal-file", str(real)]) == 0
    assert real.read_text() == before
    assert mod.main(["--heal-file", str(tmp_path / "nope.jsonl")]) == 0


def test_scan_reads_utf8_title_on_any_platform(mod, tmp_path):
    real = tmp_path / "t.jsonl"
    real.write_bytes('{"type":"user"}\n{"type":"custom-title","customTitle":"worker-1 \u00b7 Worker"}\n'.encode("utf-8"))
    assert mod.scan(real).title == "worker-1 \u00b7 Worker"
