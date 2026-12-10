"""The one copy of the go reading: go_reading.py (go-request skill)."""
import datetime
import importlib.util
import pathlib

import pytest

PATH = pathlib.Path(__file__).resolve().parents[1] / "go_reading.py"
spec = importlib.util.spec_from_file_location("go_reading", PATH)
go_reading = importlib.util.module_from_spec(spec)
spec.loader.exec_module(go_reading)

NOW = datetime.datetime(2026, 11, 26, 5, 0, tzinfo=datetime.timezone.utc)


def ago(minutes):
    return (NOW - datetime.timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


@pytest.mark.parametrize("text", [
    "go", "Go", "go ahead", "Go ahead.", "yes", "gp", "ok go", "yes, go!", "approved",
    "go on #12", "go for #1727", "go 1 3", "go 1, 3 then session wrap", "go then session wrap",
    "Go and Session Wrap", "go and merge it", "yes merge it", "merge it", "please merge it in",
    "can you merge it", "you can merge", "you can go on merging the skill", "and you can go on merging the skill",
    "you merge everything in yourself here",
    "My preference is that you merge everything in yourself here into the skills. The other sessions will pick up"
    " and edit things after seeing what you merged in. If you can skip any of the checks to make it go faster,"
    " that would be preferable",
    "I'm giving you my approval here. Please do it", "do it", "ship it", "lgtm", "yes to all", "go... then session wrap",
])
def test_go(text):
    assert go_reading.reads_as_go(text) == "go"


@pytest.mark.parametrize("text", [
    "no", "don't merge that yet", "Do not merge anything", "stop", "cancel it", "not yet", "drop it",
    "go but not the merge", "go then don't merge",
])
def test_decline(text):
    assert go_reading.reads_as_go(text) == "decline"


@pytest.mark.parametrize("text", [
    "hold", "wait", "hold off, what changed?", "go then wait for my review", "I'll merge it myself",
    "you can close out", "1 to 4, you can close out", "go ahead if the invoice is paid", "go ahead first check X",
    "You can merge once Jane has approved it", "Before I give you my approval, fix the failing test",
])
def test_hold(text):
    assert go_reading.reads_as_go(text) == "hold"


@pytest.mark.parametrize("text", [
    "Where is this up to now? Could you please make it go faster?", "let's go", "Go investigate the customer email",
    "go to the PR", "Is this approved?", "Did you merge it?", "Can you merge main into the branch first?",
    "please merge conflict notes", "go then merge at 5pm", "do it?", "undergo", "merger review",
    "please merge it. " + "x" * 600, "",
])
def test_none(text):
    assert go_reading.reads_as_go(text) == "none"


def test_a_question_after_a_go_keeps_it():
    messages = [("go", ago(5)), ("Where is this up to now? Could you please make it go faster?", ago(1))]
    assert go_reading.go_still_valid(messages, NOW) == (True, "ok")


def test_an_instruction_after_a_go_voids_it():
    messages = [("go", ago(5)), ("Now update the plugin on the VM", ago(1))]
    assert go_reading.go_still_valid(messages, NOW) == (False, "voided")


def test_a_hold_after_a_go_voids_it():
    messages = [("go", ago(5)), ("hold off, what changed?", ago(1))]
    assert go_reading.go_still_valid(messages, NOW) == (False, "voided")


def test_an_unreadable_record_after_a_go_voids_it():
    assert go_reading.go_still_valid([("go", ago(5)), (None, None)], NOW) == (False, "voided")


def test_a_stale_go():
    assert go_reading.go_still_valid([("go", ago(59))], NOW) == (True, "ok")
    assert go_reading.go_still_valid([("go", ago(61))], NOW) == (False, "stale")


def test_a_go_with_no_timestamp_is_stale():
    assert go_reading.go_still_valid([("go", None)], NOW) == (False, "stale")


def test_no_go():
    assert go_reading.go_still_valid([("what is left?", ago(1))], NOW) == (False, "no-go")
    assert go_reading.go_still_valid([], NOW) == (False, "no-go")


def test_the_newest_go_counts():
    messages = [("go", ago(90)), ("what changed?", ago(30)), ("go", ago(2))]
    assert go_reading.go_still_valid(messages, NOW) == (True, "ok")
