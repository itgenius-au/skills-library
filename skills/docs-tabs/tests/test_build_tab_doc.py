"""Offline tests for build_tab_doc.py (no network, no Docs API)."""
import importlib.util
import json
import pathlib
import subprocess
import sys

import pytest

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "build_tab_doc.py"
_spec = importlib.util.spec_from_file_location("btd", SCRIPT)
btd = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(btd)


def run(*args):
    return subprocess.run([sys.executable, str(SCRIPT), *map(str, args)],
                          capture_output=True, text=True)


def test_ascii_ranges():
    reqs = btd.build_tab_content_requests("t.x", [
        {"type": "h1", "text": "Hi"},
        {"type": "bullet", "items": ["a", "b"]},
    ])
    h1 = reqs[1]["updateParagraphStyle"]["range"]
    assert (h1["startIndex"], h1["endIndex"]) == (1, 4)
    bl = reqs[2]["createParagraphBullets"]["range"]
    assert (bl["startIndex"], bl["endIndex"]) == (4, 8)


def test_emoji_counts_as_two_utf16_units():
    # "😀" is outside the BMP: 1 code point, 2 UTF-16 units. The Docs API counts units.
    reqs = btd.build_tab_content_requests("t.x", [
        {"type": "h1", "text": "Hi 😀"},
        {"type": "bullet", "items": ["a"]},
    ])
    h1 = reqs[1]["updateParagraphStyle"]["range"]
    assert h1["endIndex"] == 1 + len("Hi ") + 2 + 1  # 7
    bl = reqs[2]["createParagraphBullets"]["range"]
    assert bl["startIndex"] == h1["endIndex"]


def test_callout_bold_excludes_trailing_blank_paragraph():
    reqs = btd.build_tab_content_requests("t.x", [{"type": "callout", "text": "x"}])
    rng = reqs[1]["updateTextStyle"]["range"]
    # "⚠ x\n\n" starts at 1; bold covers "⚠ x\n" only
    assert (rng["startIndex"], rng["endIndex"]) == (1, 5)


def test_block_after_callout_starts_after_blank_paragraph():
    reqs = btd.build_tab_content_requests("t.x", [
        {"type": "callout", "text": "a😀"},
        {"type": "h1", "text": "X"},
    ])
    bold = reqs[1]["updateTextStyle"]["range"]
    h1 = reqs[2]["updateParagraphStyle"]["range"]
    assert bold["endIndex"] == 1 + btd.u16("⚠ a😀\n")
    assert h1["startIndex"] == bold["endIndex"] + 1  # the unstyled blank paragraph


@pytest.mark.parametrize("args", [["phase1"], ["phase2", "spec.json", "reply.json"]])
def test_missing_args_prints_usage(tmp_path, args):
    r = run(*args)
    assert r.returncode != 0
    assert "usage" in r.stderr.lower()
    assert "Traceback" not in r.stderr


def test_tab_count_mismatch_is_refused(tmp_path):
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"tabs": [{"title": t} for t in "ABC"]}))
    reply = tmp_path / "reply.json"
    reply.write_text(json.dumps({"replies": [
        {}, {"addDocumentTab": {"tabProperties": {"tabId": "t.b"}}}]}))
    r = run("phase2", spec, reply, tmp_path / "out")
    assert r.returncode != 0
    assert "tab count mismatch" in r.stderr


def test_phase2_api_error_reply_is_explained(tmp_path):
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"tabs": [{"title": "A", "blocks": []}]}))
    reply = tmp_path / "reply.json"
    reply.write_text(json.dumps({"error": {"code": 400, "message": "Invalid requests[1]"}}))
    r = run("phase2", spec, reply, tmp_path / "out")
    assert r.returncode != 0
    assert "Invalid requests[1]" in r.stderr
    assert "Traceback" not in r.stderr


def test_empty_tabs_is_refused(tmp_path):
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"tabs": []}))
    r = run("phase1", spec, tmp_path / "req.json")
    assert r.returncode != 0
    assert "Traceback" not in r.stderr


def test_tab_without_blocks_is_allowed(tmp_path):
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"tabs": [{"title": "A"}, {"title": "B"}]}))
    reply = tmp_path / "reply.json"
    reply.write_text(json.dumps({"replies": [
        {}, {"addDocumentTab": {"tabProperties": {"tabId": "t.b"}}}]}))
    r = run("phase2", spec, reply, tmp_path / "out")
    assert r.returncode == 0, r.stderr
    # a tab with no content gets no file, so no empty batchUpdate is ever sent
    assert not (tmp_path / "out.00.json").exists()
    assert not (tmp_path / "out.01.json").exists()


def test_phase1_then_phase2_round_trip(tmp_path):
    spec = tmp_path / "spec.json"
    spec.write_text(json.dumps({"tabs": [
        {"title": "A", "icon": "📄", "blocks": [{"type": "body", "text": "x"}]},
        {"title": "B", "blocks": [{"type": "h2", "text": "y"}]},
    ]}))
    req = tmp_path / "req.json"
    assert run("phase1", spec, req).returncode == 0
    reqs = json.loads(req.read_text())["requests"]
    assert reqs[0]["updateDocumentTabProperties"]["tabProperties"]["tabId"] == "t.0"
    assert reqs[1]["addDocumentTab"]["tabProperties"] == {"title": "B", "index": 1}
