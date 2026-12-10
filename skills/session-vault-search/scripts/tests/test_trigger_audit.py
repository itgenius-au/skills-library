"""Pure-logic tests for trigger-audit.py. No network, no bq."""
import argparse
import datetime as dt
import importlib.util
import os
import re

import pytest

_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "trigger-audit.py")
_spec = importlib.util.spec_from_file_location("trigger_audit", _PATH)
ta = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ta)

T0 = dt.datetime(2026, 1, 1, 12, 0, 0)
FAMS = [("status", re.compile(r"where are we|what.?s left", re.I)),
        ("wrap", re.compile(r"wrap up", re.I))]


def prompt(text, minutes=0, session="s1", vault="v"):
    return {"vault": vault, "session_id": session, "ts": T0 + dt.timedelta(minutes=minutes), "text": text}


def call(skill, minutes, session="s1", vault="v"):
    return {"vault": vault, "session_id": session, "ts": T0 + dt.timedelta(minutes=minutes), "skill": skill}


def test_parse_ts_epoch_string():
    assert ta.parse_ts("1767268800.0") == dt.datetime(2026, 1, 1, 12, 0, 0)


def test_parse_ts_iso_variants():
    want = dt.datetime(2026, 1, 1, 12, 0, 0)
    assert ta.parse_ts("2026-01-01 12:00:00 UTC") == want
    assert ta.parse_ts("2026-01-01 12:00:00") == want
    assert ta.parse_ts("2026-01-01T12:00:00Z") == want


@pytest.mark.parametrize("text", [
    "Your response above was cut off", "<command-name>x", "[Image #1]", "Caveat: foo",
    "Base directory for this skill", "here is the pickup prompt", "a Resume Prompt",
    "(re-invocation of /foo)"])
def test_is_automated_true(text):
    assert ta.is_automated(text)


def test_is_automated_false():
    assert not ta.is_automated("where are we on this?")


def test_classify_multi_family():
    assert ta.classify("where are we, then wrap up", FAMS) == ["status", "wrap"]
    assert ta.classify("hello", FAMS) == []


def test_hit_inside_window():
    rows = ta.audit([prompt("where are we?")], [call("myplugin:x", 5)], "x", FAMS, 10, 400)
    assert len(rows) == 1 and rows[0]["hit"]


def test_miss_outside_window():
    rows = ta.audit([prompt("where are we?")], [call("x", 11)], "x", FAMS, 10, 400)
    assert not rows[0]["hit"]


def test_call_before_prompt_is_miss():
    rows = ta.audit([prompt("where are we?", 5)], [call("x", 1)], "x", FAMS, 10, 400)
    assert not rows[0]["hit"]


def test_miss_other_session():
    rows = ta.audit([prompt("where are we?")], [call("x", 1, session="s2")], "x", FAMS, 10, 400)
    assert not rows[0]["hit"]


def test_other_skills_captured_and_capped():
    calls = [call("a", 1), call("b", 2), call("a", 3), call("c", 4), call("d", 5)]
    rows = ta.audit([prompt("where are we?")], calls, "x", FAMS, 10, 400)
    assert rows[0]["other_skills"] == ["a", "b", "c"] and not rows[0]["hit"]


def test_max_len_drop():
    assert ta.audit([prompt("where are we " + "x" * 50)], [], "x", FAMS, 10, 20) == []


def test_automated_drop():
    assert ta.audit([prompt("[Image] where are we")], [], "x", FAMS, 10, 400) == []


def test_no_family_dropped():
    assert ta.audit([prompt("hello there")], [], "x", FAMS, 10, 400) == []


def test_substring_match():
    rows = ta.audit([prompt("wrap up")], [call("myplugin:x", 1)], "x", FAMS, 10, 400)
    assert rows[0]["hit"]


def test_summarize():
    rows = ta.audit([prompt("where are we, wrap up", 0), prompt("what's left", 30, vault="w")],
                    [call("x", 1)], "x", FAMS, 10, 400)
    s = ta.summarize(rows)
    assert s["families"]["status"] == {"asks": 2, "hits": 1}
    assert s["families"]["wrap"] == {"asks": 1, "hits": 1}
    assert s["vaults"]["v"] == {"asks": 1, "hits": 1}
    assert s["vaults"]["w"] == {"asks": 1, "hits": 0}


def test_validators():
    assert ta.parse_vault("your-project") == ("your-project", ta.DEFAULT_DATASET)
    assert ta.parse_vault("your-project.ds_1") == ("your-project", "ds_1")
    with pytest.raises(argparse.ArgumentTypeError):
        ta.parse_vault("Bad Project")
    with pytest.raises(argparse.ArgumentTypeError):
        ta.valid_id("x`; DROP")
    assert ta.valid_skill("myplugin:my-skill_2") == "myplugin:my-skill_2"
    with pytest.raises(argparse.ArgumentTypeError):
        ta.valid_skill("bad skill'")
    with pytest.raises(argparse.ArgumentTypeError):
        ta.valid_date("2026-13-01")
