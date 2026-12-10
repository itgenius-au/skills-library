"""replace_in_description.py: fix an exact substring in a description. No network."""
import json
import sys

import pytest

import replace_in_description as rid

GID = "1210000000000004"
URL = f"https://app.asana.com/0/0/{GID}/f"
GARBLED = "ðŸ“Œ"  # what a pushpin became under cp1252
PIN = "\U0001F4CC"
START = f"<body><strong>{GARBLED} Status</strong>\nSee the doc.\n<hr>{GARBLED} again</body>"
ONCE = f"<body><strong>{GARBLED} Status</strong>\nSee the doc.</body>"


class FakeAsana:
    def __init__(self, notes, readback=None):
        self.notes = notes
        self.readback = readback  # None = echo what was written
        self.calls = []

    def __call__(self, method, path, token, data=None, params=None):
        self.calls.append((method, path, data))
        if method == "PUT":
            self.notes = data["data"]["html_notes"]
            return {"data": {}}
        if self.readback is not None and any(c[0] == "PUT" for c in self.calls):
            return {"data": {"html_notes": self.readback}}
        return {"data": {"html_notes": self.notes}}

    @property
    def puts(self):
        return [c for c in self.calls if c[0] == "PUT"]


def run(monkeypatch, fake, *argv):
    monkeypatch.setattr(rid, "request", fake)
    monkeypatch.setattr(rid, "fetch_token", lambda *a, **k: "TOK")
    monkeypatch.setattr(sys, "argv", ["replace_in_description.py", GID, *argv])
    rid.main()


def test_single_match_is_replaced_and_read_back(monkeypatch, capsys):
    fake = FakeAsana(ONCE)
    run(monkeypatch, fake, "--old", GARBLED, "--new", PIN)
    assert len(fake.puts) == 1
    assert fake.puts[0][2]["data"]["html_notes"] == ONCE.replace(GARBLED, PIN)
    out = capsys.readouterr().out
    assert "1 match(es)" in out and "read back OK" in out and URL in out
    assert [c[0] for c in fake.calls] == ["GET", "GET", "PUT", "GET"]


def test_no_author_line_is_added(monkeypatch):
    fake = FakeAsana(ONCE)
    run(monkeypatch, fake, "--old", "See the doc.", "--new", "See the guide.")
    assert fake.notes == ONCE.replace("See the doc.", "See the guide.")
    assert "Written by Claude" not in fake.notes


def test_zero_matches_exits_2_and_writes_nothing(monkeypatch, capsys):
    fake = FakeAsana(ONCE)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--old", "not there", "--new", "x")
    assert exc.value.code == 2
    assert fake.puts == []
    assert "0 time(s)" in capsys.readouterr().err


def test_two_matches_without_count_exits_2_and_writes_nothing(monkeypatch, capsys):
    fake = FakeAsana(START)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--old", GARBLED, "--new", PIN)
    assert exc.value.code == 2
    assert fake.puts == []
    assert "2 time(s)" in capsys.readouterr().err


def test_count_2_replaces_both(monkeypatch):
    fake = FakeAsana(START)
    run(monkeypatch, fake, "--old", GARBLED, "--new", PIN, "--count", "2")
    assert fake.notes == START.replace(GARBLED, PIN)
    assert GARBLED not in fake.notes


def test_count_that_does_not_match_exits_2(monkeypatch):
    fake = FakeAsana(START)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--old", GARBLED, "--new", PIN, "--count", "3")
    assert exc.value.code == 2 and fake.puts == []


def test_empty_old_is_refused(monkeypatch):
    fake = FakeAsana(ONCE)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--old", "", "--new", "x")
    assert exc.value.code == 2 and fake.calls == []


@pytest.mark.parametrize("new", ["<p>para</p>", "a<br>b", "<div>x</div>", "<img src=\"x\">", "<th>h</th>"])
def test_new_text_with_a_rejected_tag_is_refused(monkeypatch, capsys, new):
    fake = FakeAsana(ONCE)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--old", "See the doc.", "--new", new)
    assert exc.value.code == 2 and fake.puts == []
    assert "Asana rejects" in capsys.readouterr().err


def test_a_result_that_is_not_well_formed_is_refused(monkeypatch, capsys):
    fake = FakeAsana(ONCE)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--old", "See the doc.", "--new", "<strong>open")
    assert exc.value.code == 2 and fake.puts == []
    assert "not well-formed" in capsys.readouterr().err


def test_an_already_unbalanced_description_can_still_be_fixed(monkeypatch):
    broken = "<body><strong>teh title</body>"
    fake = FakeAsana(broken)
    run(monkeypatch, fake, "--old", "teh", "--new", "the")
    assert fake.notes == "<body><strong>the title</body>"


def test_hr_and_self_closing_mentions_are_well_formed(monkeypatch):
    notes = '<body>a<hr>b <a data-asana-gid="1"/> typo</body>'
    fake = FakeAsana(notes)
    run(monkeypatch, fake, "--old", "typo", "--new", "fixed")
    assert fake.notes.endswith("fixed</body>")


def test_dry_run_sends_no_put_and_shows_context(monkeypatch, capsys):
    fake = FakeAsana(ONCE)
    run(monkeypatch, fake, "--old", "See the doc.", "--new", "See the guide.", "--dry-run")
    assert fake.puts == []
    out = capsys.readouterr().out
    assert "1 match(es)" in out and "[See the doc.]" in out and "[See the guide.]" in out
    assert "DRY RUN" in out


def test_readback_mismatch_exits_1(monkeypatch, capsys):
    fake = FakeAsana(ONCE, readback=ONCE)  # Asana kept the old text
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--old", GARBLED, "--new", PIN)
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "FAILED" in err and URL in err


def test_readback_failure_exits_1(monkeypatch, capsys):
    class Boom(FakeAsana):
        def __call__(self, method, path, token, data=None, params=None):
            if method == "GET" and self.puts:
                raise RuntimeError("down")
            return super().__call__(method, path, token, data, params)

    fake = Boom(ONCE)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--old", GARBLED, "--new", PIN)
    assert exc.value.code == 1
    assert "FAILED" in capsys.readouterr().err


def test_pairs_apply_in_order_each_to_the_previous_result(monkeypatch):
    fake = FakeAsana("<body>one two</body>")
    run(monkeypatch, fake, "--old", "one", "--new", "two", "--old", "two two", "--new", "three")
    assert fake.notes == "<body>three</body>"


def test_unequal_old_and_new_is_an_argument_error(monkeypatch):
    fake = FakeAsana(ONCE)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--old", "a", "--old", "b", "--new", "x")
    assert exc.value.code == 2 and fake.calls == []


def test_pairs_file_is_read_as_utf8(monkeypatch, tmp_path):
    path = tmp_path / "pairs.json"
    path.write_bytes(json.dumps([{"old": GARBLED, "new": PIN}], ensure_ascii=False).encode("utf-8"))
    fake = FakeAsana(ONCE)
    run(monkeypatch, fake, "--pairs-file", str(path))
    assert fake.notes == ONCE.replace(GARBLED, PIN)


def test_bad_pairs_file_exits_2(monkeypatch, tmp_path):
    path = tmp_path / "pairs.json"
    path.write_text('{"old": "a"}')
    fake = FakeAsana(ONCE)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--pairs-file", str(path))
    assert exc.value.code == 2 and fake.calls == []


def test_pairs_file_and_old_together_are_refused(monkeypatch, tmp_path):
    path = tmp_path / "pairs.json"
    path.write_text('[{"old": "a", "new": "b"}]')
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, FakeAsana(ONCE), "--pairs-file", str(path), "--old", "a", "--new", "b")
    assert exc.value.code == 2


class ChangingAsana(FakeAsana):
    """A teammate edits the description between the first read and the write."""

    def __call__(self, method, path, token, data=None, params=None):
        out = super().__call__(method, path, token, data, params)
        if method == "GET" and len(self.calls) == 1:
            self.notes = self.notes.replace("See the doc.", "See the doc. Teammate note.")
        return out


def test_a_description_changed_since_the_read_is_not_overwritten(monkeypatch):
    fake = ChangingAsana(ONCE)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--old", GARBLED, "--new", PIN)
    assert exc.value.code == 3
    assert fake.puts == []
    assert "Teammate note." in fake.notes


def test_read_back_that_lost_a_section_fails(monkeypatch, capsys):
    lost = f"<body><strong>{PIN} Status</strong></body>"  # the new word is there, a line is gone
    fake = FakeAsana(ONCE, readback=lost)
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--old", GARBLED, "--new", PIN)
    assert exc.value.code == 1
    assert "differs from what was written" in capsys.readouterr().err


def test_read_back_with_only_reformatted_markup_passes(monkeypatch, capsys):
    reformatted = ONCE.replace(GARBLED, PIN).replace("\n", "  \n ")
    fake = FakeAsana(ONCE, readback=reformatted)
    run(monkeypatch, fake, "--old", GARBLED, "--new", PIN)
    assert "read back OK" in capsys.readouterr().out


def test_read_back_that_merges_adjacent_tags_passes(monkeypatch, capsys):
    start = "<body><strong>foo</strong><strong>bar</strong> teh</body>"
    merged = "<body><strong>foobar</strong> the</body>"
    fake = FakeAsana(start, readback=merged)
    run(monkeypatch, fake, "--old", "teh", "--new", "the")
    assert "read back OK" in capsys.readouterr().out


@pytest.mark.parametrize("stored", ["&quot;Small Business&quot;", "&#34;Small Business&#34;"])
def test_read_back_with_quotes_stored_as_entities_passes(monkeypatch, capsys, stored):
    # Seen 2026-11-26: Asana stored the straight quotes of the new text as entities, and the
    # read-back printed a false FAILED although the write had landed.
    start = "<body>Title: Small Business Leaders</body>"
    fake = FakeAsana(start, readback=f"<body>Title: {stored}</body>")
    run(monkeypatch, fake, "--old", "Small Business Leaders", "--new", '"Small Business"')
    assert "read back OK" in capsys.readouterr().out


def test_read_back_with_entity_quotes_still_catches_a_lost_new_text(monkeypatch, capsys):
    start = "<body>Title: Small Business Leaders</body>"
    fake = FakeAsana(start, readback="<body>Title: &quot;Small&quot;</body>")
    with pytest.raises(SystemExit) as exc:
        run(monkeypatch, fake, "--old", "Small Business Leaders", "--new", '"Small Business"')
    assert exc.value.code == 1
    assert "FAILED" in capsys.readouterr().err
